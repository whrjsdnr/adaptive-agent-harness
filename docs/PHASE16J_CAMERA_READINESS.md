# Phase 16-J: explicit Bridge Runtime and Camera readiness

Reuse the Phase16-I successful existing-image ABI execution and Phase16-H persistent
Camera Helper. No installation, recompile, Export, Load, image acceptance or Live
authority is implied by this preparation.

`camera_runtime.bridge_camera_execution_plan` extends the existing Camera binding,
ABI validator and video storage planner. The chosen path is an explicit command
over immutable image618db741..., with UID65532, read-only RootFS/support,
network none, /work, the ABI-qualified library path and a fresh session partition.
The original image's installer Entrypoint/Cmd remains unaccepted. Config-only
repair is an alternative requiring its own image acceptance; it is unnecessary
for this explicit-command path. The final multi-process Supervisor argv is unbound
until camera/reader/Agent packaging is complete. No implicit installer execution.

`prepare_camera_e2e_readiness.py` reads saved evidence without Docker or network.
It revalidates the successful Bridge receipt/ledger/Audit/hash-index and prior
independent restore; the existing Helper's receipt and persistent artifact; the
32 selected-model resources; and the original registered Agent source. Model/world
bytes, original Agent code and old execution records are never changed. RootFS
module lookup is static evidence, not a Python import test. In the existing image,
cv2 and pydantic paths are absent. The Agent's exact requirements remain inputs,
not permission to install or upgrade a package.

The existing x500_mono_cam model declares a1280x960,30Hz camera with camera_link.
Topic, image encoding, CameraInfo/calibration and actual header/frame/rate need
Live discovery. A declaration cannot fill a reception stage. Only GZ-to-ROS image
and CameraInfo mappings are proposed. No arming, Offboard or motor topic is added.
Discovered topic strings must pass identifier validation before remapping. A
proposed string is still not an observed topic. QoS publisher settings must be
verified against the pinned Bridge and reader's BEST_EFFORT/VOLATILE intent.

Reuse SensorAdapter -> VisionFileInputAdapter and vision_results. Target384x288,
30FPS,120frames,64MiB; the conservative rawAVI+sidecar/output/runtime reservation
is56,720,192bytes. Retain source timestamps, inspect actual frame IDs, enforce queue
and CFR jitter limits and fail rather than synthesize frames. Resize retains native
CameraInfo separately; unchanged intrinsics cannot be called resized calibration.
Original zone pixel geometry is checked; its physical meaning and moving-drone
suitability remain UNKNOWN. Agent opens a sealed native AVI using its existing CLI;
OCI decoder acceptance and real output/collector/Runner evidence are future gates.

The six independent DATA_FIT stages are declaration, Gazebo image observation,
ROS image reception, adapter output, Agent input and Agent output. Current state:
STATIC declaration, offline adapter proof, no camera image or Agent Live proof.
No DATA_FIT PASS, CAMERA_RUNTIME_READY or E2E VERIFIED follows from ABI success.

New exact DEV_TEST review/session is required for any actual camera/Bridge/reader/
Agent execution. Keep Balanced CPU/RAM/PID/OOM/PSI controls and existing5/15/30
WAL/FULL durability, Drain/checkpoint, separate-process restore and owned-only
cleanup. Do not prepare an executable approval request with unresolved dependency,
mount, Supervisor or Agent runtime contracts. Old completed/HALTED sessions stay
unchanged. Managed policy and Phase6A BLOCKED/INCONCLUSIVE stay unchanged.

## Vision dependency and support packaging closure

The original Agent pins opencv-contrib-python4.10.0.84, numpy1.26.4, pandas2.2.2
and matplotlib3.8.4. Pydantic2.13.5+ and packaging are AAH dependencies. The local
Agent environment is CPython3.10; the prior actual OCI inventory reports3.12.3.
Never mount that .venv. Its OpenCV cp37-abi3 files are only a reuse candidate:
local RECORD consistency, license metadata and ELF dependencies do not establish
publisher authenticity or successful loading against OCI numpy/GL/FFmpeg.
Existing cp310 NumPy extensions are ineligible for cp312; the cached numpy2.5.3
Wheel conflicts with the unchanged Agent pin. The saved RootFS already includes
numpy1.26.4 metadata but actual versions/imports must still be checked.

The six local AAH Wheel candidates have exact hashes, RECORD and metadata closure
checks via the existing wheel_review. SATISFIABLE is not install authority: the
existing content policy rejects pydantic/networks.py. No exception, installer
approval or source authenticity is manufactured; old exceptions/receipts are not
transferred to a new environment. No new download is performed.

`vision_packaging.prepare_camera_package` uses the existing exclusive package
writer, copies only hash-bound original Agent files/zone bytes, prepares the
headless overlay of the existing Supervisor, and packages AAH source as a zip.
RO files0444 and directories0555, exact manifest/file-set checks and an explicit
PYTHONPATH zip prefix work with PYTHONSAFEPATH1. Dependencies are not taken from
host site-packages. The verified Helper is mounted RO at the reviewed helper and
Gazebo observation tool paths. No recompile is involved. New profile, namespace,
Mount and command hashes must be fixed in the next exact session.

The new runtime glue reuses the original Gazebo/PX4/DDS process lifecycle/reaper,
SensorDiscovery, SensorAdapter.offer_ros, VisionFileInputAdapter and native result
collector. It checks versions before starting a simulator, captures120 real
messages within the existing20s/queue/storage contract, and only then invokes the
unchanged Agent CLI on sealed AVI. It requires observed CameraInfo, preserves
stamps/Frame ID, checks original source/zone hashes, bounds output/time, and
reaps the Agent process group. Failure remains failure; no Mock Agent is provided.

The package's default binding is deliberately disabled and has no session/review,
actual topic provision or Bridge command. Guest UID/GID, network namespace,
readonly RootFS, CPU2/RAM3GiB/swap0/PID128 checks are mandatory before dispatch.
Offline syntax/import/fixture/package checks are not kernel enforcement or OCI
runtime proof. A fresh approved host session remains the authority. The host
executor still must join actual input/output/cleanup/Receipt/SQLite evidence;
there is no automatic acceptance of non-telemetry output or of the installer
image Config. Keep DATA_FIT UNKNOWN until actual reception and Agent processing.

## Content review and native dependency closure

`wheel_review.credential_match_context` records AST docstring spans, scanner match
hashes and source positions without disclosing matched text. Its classification
stays UNKNOWN: even a real credential can occur in a docstring. The exact cached
Pydantic2.13.5 networks.py has eleven URL authentication documentation examples;
the separate typed FALSE_POSITIVE review grants no installation authority. Reuse
still requires the existing exact review/scanner/member/Wheel/environment-bound,
unexpired CredentialContentApproval. The scanner and Managed policy are unchanged.
Preliminary diagnostic reviews are retained; only the prepared-final review uses
the preserved scanner hash. No approval is synthesized from context evidence.

`inspect_vision_dependencies.opencv_target_abi_analysis` uses held file descriptors
and RECORD checks before readelf, checks replacement/in-place modification, and
records ELF, SONAME, DT_NEEDED, RPATH and GLIBC/GLIBCXX version names. CP37 ABI3
tags intersect CP312 tags; the36 local native files' dependency names have Bundle
or saved RootFS path candidates. This does not prove search-path resolution,
symbols, relocations, NumPy ABI, decoder support or publisher authenticity. Preserve
the complete opencv_contrib_python.libs layout and license files. Do not transplant
host cp310 NumPy or mount its .venv. Existing OCI NumPy1.26.4 is the candidate.

The next exact DEV_TEST scope must bind permitted local dependency provenance,
content approval, isolated payload materialization and an explicit CPython3.12
import/native-load/NumPy/AVI-decoder probe under UID65532/PYTHONSAFEPATH1/RO mounts.
Only after this succeeds can a separately bound Camera/Bridge/Agent path activate.
No new download, installation, image operation or Docker probe is authorized by
offline dependency analysis. Runtime readiness and DATA_FIT remain unverified.

## Exact local dependency Probe review

`prepare_vision_dependency_review.py` prepares the
`VISION_LOCAL_DEPENDENCY_EXISTING_IMAGE_PROBE` operation. It reuses the existing
Bridge review/executor, grants, image identity, Watchdog, Critical barriers,
stage journal, owned-only cleanup and separate-process durability restore.
Required grants are SESSION_OPEN, INSTALL_ENVIRONMENT, INVOKE_TOOL and
TERMINATE_AGENT. BUILD_IMAGE and network permissions are excluded. One container,
one disposable materialization and one combined Probe are proposed; no old grant
or HALTED ledger is resumed. Missing exact content approval fails before Docker.

The six original Wheel files remain in the existing cache and are not added to
the32-file execution package. The request binds each Wheel and member hash,
Pydantic typed review and a dependency environment hash. Only after explicit
environment-bound content approval and session approval can the executor expose
these exact Wheels through individual RO file mounts. The guest extracts only
approved members into /work tmpfs, without pip, hooks, .pth, .data or network.
The temporary site directory is an explicit trusted path with PYTHONSAFEPATH1;
the original Wheel, RECORD and licenses are unchanged. No docstring stripping or
package-wide content exception is introduced.

The172 RECORD-verified local OpenCV files are copied to a separate RO payload,
preserving cv2, bundled .libs and notices. All other host venv files are excluded.
Local RECORD establishes consistency, not publisher authentication; the exact
payload's user-local provenance limitation is part of the requested scope.
This is package preparation, not host/OCI installation or module execution.

After enforcing the existing UID65532/cgroup/network/RO gates and Bridge ABI,
the guest probes cv2/NumPy/Pydantic/core and exact module versions, readelf/ldd
for their native extensions, Pydantic validation and original output-column
contract. It uses the existing SensorAdapter and AVI writer to construct a
120-frame384x288/30FPS synthetic RGB fixture. OpenCV FFMPEG must open/decode every
BGR pixel under64MiB. Stages are flushed immediately with continuous sequence
numbers. Synthetic decoder success is not Camera data, Agent execution or output
success. The decoder releases its handle, the adapter removes owned files and
the temporary dependency directory is removed before success. Host semantic
validation and durability/independent restore remain required for final verdicts.

The image's original Config remains unaccepted; the Probe uses the reviewed
explicit command. A successful dependency Probe enables subsequent Camera review,
but cannot itself set CAMERA_E2E_READY or DATA_FIT PASS. Actual observed topics,
calibration/QoS/header contracts and host Camera output/Receipt joining are still
required before that Live execution.

### Wheel Mount access preflight

The approved original-cache file mounts were blocked before SESSION_OPEN: five
Wheel files are0600 owned1000:1000 and cannot be read by guest UID/GID65532.
No container was created and the PREPARED ledger/budget was preserved. Host-side
hash validation alone does not establish guest read access. Original cached file
permissions and contents must not be changed to recover this path.

Preparation now creates exclusive exact-size/SHA256-verified0444 Wheel copies in
a dedicated0555 directory, retaining original source paths and provenance. New
Mount sources and the content environment hash require a new exact approval.
`mount_access_contract` checks POSIX UID/GID read access and directory traversal
within every guest-visible bind root, rejects symlinks/hardlinks/unsupported ACLs,
and binds device/inode/owner/mode. The executor compares that contract before any
Docker request. Host ancestors above a bind root belong to the daemon's source
resolution; they are not guest-visible path ancestors. This static DAC check is
distinct from a real guest open/import. RO Mounts and RootFS are still inspected
after container creation, and actual loading is only proven by the approved Probe.

### First dependency Probe: native extension mapping failure

The approved six-Wheel session ran one OCI Probe. All eleven Bridge stages
completed; the guest passed the CPython3.12 and isolation gates, read/verified the
Wheel/native payloads, and reached Pydantic import after cv2 and NumPy imports.
The pydantic_core extension failed with `failed to map segment from shared object`.
Version/ELF/decoder completion was not recorded, so this does not establish Vision
ABI readiness. Audit16/16, Critical4/4, Drain/checkpoint/independent restore and
owned-only cleanup passed. The execution ledger is HALTED with Probe1/1 consumed.
No retry or old ledger reactivation is allowed.

The captured Docker /work tmpfs configuration omitted an explicit exec option;
effective guest mountinfo was not retained, so noexec remains a leading candidate
rather than a confirmed kernel-level cause. Future source first records the
actual longest-matching mountinfo entry and rejects noexec/RO/non-tmpfs native
materialization. Each module import now flushes its version/origin/hash or failure
before the next import, preserving partial Vision evidence.

The previous /work exec proposal is withdrawn: /work must remain noexec. The
preparer requires `--native-extension-overlay` for a new exact review. It rejects
an exec /work command and explicitly retains noexec/nosuid/nodev and resource
limits. No remount, privileged operation, memfd bypass or old-session retry.

## Pydantic core native-only overlay recovery

Option B is selected for review: extract only the exact RECORD-verified CP312
pydantic_core extension from the existing Wheel to a new sealed0444 artifact,
record its ELF64/x86_64/DT_NEEDED/symbol requirements and licence provenance,
and propose one readonly file bind at /opt/vision-native-ext/pydantic_core/...
Standard image package directories remain read-only and unchanged. The original
six Wheels and172-file OpenCV payload are reused; no download/image/reinstall.

Python/metadata/license files are materialized from approved unchanged Wheels in
noexec /work. The core native member is hash-checked but omitted from /work.
The unchanged pydantic_core/__init__.py is loaded with an explicit package search
path: first the native-only RO directory, then its original pure-Python package
directory. Init/member/Wheel hashes, module origin, UID/GID, file mode/inode and
the search-path override are bound to the new review and environment. No source,
Wheel RECORD or system package is edited. Existing content approval does not
automatically authorize this different environment.

Before import the guest stores raw mountinfo, requires noexec tmpfs /work and an
exact RO native file mount without noexec, and records the native file's identity
and readelf/ldd results. Effective flags remain unknown until a new approved Live.
Independent NumPy/cv2/core/Pydantic import, Schema, FFmpeg, AVI and Cleanup stages
retain commands/codes/stdout/stderr/hashes/times even if a later stage fails.
Host acceptance checks the core's loaded path/hash and all required journal
stages. Synthetic120-frame decode never establishes Gazebo camera reception or
Agent output. Past noexec causation stays UNKNOWN; future flags establish only
the newly observed mount contract.

The approved native-overlay Probe observed noexec /work and an exact readonly
ext4 native-file mount permitting executable mappings. Pydantic/core and
NumPy/cv2 imports passed; the run then halted at the full Agent pandas version
gate, before Schema/FFmpeg/AVI. The old failed run's mount flags remain unknown.
Preserve that HALTED session and its one consumed Probe. The offline repair
checks only the exact dependency/decoder Probe pins in its own journal stage;
the real Agent's strict pandas/matplotlib contract in vision_camera is unchanged.
This offline repair is not a rerun or VISION_RUNTIME_READY evidence. A future
execution needs a fresh exact review/session; no approved artifact is rewritten.

The final dependency/decoder Probe retains the valid Pydantic JSON roundtrip,
serialized output digest, invalid fps input, structured validation errors and
error message. AVI decode failure retains the number of frames actually read.
Host acceptance requires independent Probe-version, Schema, FFmpeg, AVI and all
three native ELF/loader stages, in addition to native mount/origin and Cleanup.
Readiness applies only to dependency/schema/synthetic-decoder execution. It does
not certify the Agent's pandas/matplotlib pins, real Agent output, camera topics,
original image Config acceptance or Camera E2E. A new review requests a new
environment-bound content decision and the same narrowly scoped native-file
mount; old HALTED budgets and content grants do not authorize the final Probe.
