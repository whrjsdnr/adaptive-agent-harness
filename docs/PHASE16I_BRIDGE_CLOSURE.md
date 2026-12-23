# Phase 16-I: official ROS–Gazebo bridge dependency closure

Reuse the completed Phase 16-H persistent Helper, SHA-256
`bea88f6b3cb2742c70565126fe8c6882f4c4aa74deba47395ddc5d4cc1038257`.
Its qualification covers the shared-library loader and no-argument guard, not
camera creation or Gazebo services. Do not compile it again for dependency work.
Preserve its output, Receipt, Audit, Ledger and the original accepted Runtime.

## Evidence gates

1. Official Jazzy/Harmonic support and source package.xml identify candidates.
   Source version 1.0.25 and unsigned directory listings are not binary locks.
2. Acquire repository metadata only under a new, bounded DEV_TEST approval.
   Fetching a public key establishes a candidate trust anchor, not trust by itself.
   Record its full fingerprint, bytes, source and SHA for review; never import it
   into host APT or use a system keyring merely because its filename contains ROS.
3. Reuse `apt_repository.lock_upstream_packages`: authenticate supplied InRelease
   using a reviewed keyring/fingerprint, then verify the exact Noble/amd64 Packages
   bytes, size, SHA and each selected binary row. Download URLs are derived only
   from canonical safe pool paths under the official ROS repository. Record signed
   expiry availability; a signature without Valid-Until does not establish freshness.
4. Obtain the exact accepted OCI image's installed dpkg status under a reviewed
   read-only inventory scope. Older build-environment status files are historical
   candidates, not proof of this final image's installed state.
5. Resolve Depends and Pre-Depends, alternatives, versions, Provides, Conflicts,
   Breaks and architecture against that snapshot. Preserve the explicit installed
   package reuse proof and direct/transitive graph. Reuse isolated APT simulation,
   existing DebianPackageLock/local signed repository and `validate_install_plan`.
   Require zero removals/upgrades of installed packages. Missing rows or a solver
   conflict block the lock; do not silently choose the newest version.
6. Obtain a distinct approval for exact locked DEBs, isolated installation and a
   derived image. Record original image preservation, derived ID/manifest/config,
   lineage and internal integrity. Metadata permission does not grant these actions.
7. Check actual ELF dependencies and loader paths for ROS vendor versus OSRF native
   Gazebo libraries, RMW and Image/CameraInfo type support in the derived image.
   Neither compatible major SONAMEs nor installation success prove bridge traffic.

`ROS_GZ_BRIDGE_DEPENDENCIES_LOCKED` requires authenticated complete closure and the
exact installed-state/solver evidence, not just selected signed index rows.
`ROS_GZ_BRIDGE_RUNTIME_VERIFIED` requires the actual OCI ABI evidence.
`CAMERA_E2E_READY` also requires packaging the existing Agent's runtime/decoder,
fixed model/map/helper hashes and an approved execution contract. No fixture result
or missing camera may become DATA_FIT PASS. Phase 6A stays BLOCKED/INCONCLUSIVE.

## Camera acceptance plan

Reuse `plan_camera_bridge`, SensorAdapter, VisionFileInputAdapter and the existing
Harness/Simulation/SQLite paths. Bridge only GZ_TO_ROS Image and CameraInfo, using
sensor QoS, original timestamps and frame IDs; no control/service traffic.
Discover exact topic names instead of guessing them from a model declaration.

Keep the reviewed target 384×288, 30 FPS, 120 real frames and 64 MiB storage cap.
Uncompressed BGR frame payload is 39,813,120 bytes; include row padding, AVI/index,
sidecar, Agent output and runtime headroom. Retain the previous 54.09 MiB combined
offline estimate as an estimate, then measure actual storage and memory separately.
Capture queue/drop, timestamp progression, frame ID, encoding, dimensions, observed
rate, decoder acceptance and real Agent output schema. Calibration-dependent
resize, unknown timing and camera-motion semantics retain their existing guards.
Do not fabricate frames, retime dropped data or expand storage to hide overflow.

All success gates include durable Critical Audit, bounded operational queue,
Drain, checkpoint, hash-chain/row reconciliation, separate-process Receipt/Ledger
restore, owned-resource cleanup and retained-artifact verification. Source Agent,
maps, previous HALTED records and Managed Runtime policies remain unchanged.

## Read-only TLS failure diagnosis

The first metadata session acquired the candidate key but stopped on InRelease:
curl Exit 60, certificate hostname mismatch for packages.ros.org. Packages was
not requested. Preserve that HALTED claim and all partial/Receipt/Audit/Ledger
files; another request needs a new exact scope, not the old unused third slot.

Read local curl/backend, CA paths, proxy variable presence (redacted), hosts,
resolver/WSL settings and cached evidence without DNS lookups or TLS requests.
No configured proxy is not proof against transparent network interception.
A present CA bundle is not proof of trust for the unobserved peer. The project's
Python SSL defaults differ from system curl; do not attribute curl's hostname
error to Python's default CA path or a lazily loaded cert-store count of zero.

`apt_repository.diagnose_repository_tls` classifies supplied curl errors and
compares supplied SAN/time fields offline for the fixed official host. Its result
never grants transport, chain trust, provenance or execution authority.
`redact_repository_proxy` omits username/password/path/query values, including
malformed input. This is a diagnostic extension of the repository adapter, not
a replacement TLS implementation. Actual connections must retain the TLS
library's chain/hostname/time checks. The fixed-host SAN comparison accepts only
packages.ros.org or its covering single-label *.ros.org wildcard; a matching CN
cannot override an unrelated SAN.

Without a captured certificate, report Subject/SAN/Issuer/validity/connected IP
as UNKNOWN. The existing error proves name validation failed but cannot identify
whether server routing, DNS, a proxy or another intermediary caused it. Do not
change DNS/proxy/CA settings based on that error alone. No insecure curl,
unreviewed CA addition, arbitrary mirror or signature bypass is permitted.

A separate diagnostic approval may allow one bounded lookup and one verified
SNI TLS handshake to the original host with certificate/peer-IP evidence, no
HTTP payload or package request. Validate any proposed official alternative's
provenance separately before changing a metadata URL. Even a successful TLS
diagnostic does not grant metadata acquisition or complete a dependency lock.

## Combined APT source/key provenance review

The approved two-document session retrieved the Jazzy install RST and official
ros-apt-source README over verified HTTPS. They document Noble support and
key/source packaging, but omit the actual ROS APT URI and signing fingerprint.
The Ubuntu Suites example in the install page is about ubuntu.sources, not the
ROS repository. The repo.ros2.org resource link does not identify a stable HTTPS
APT origin, and bootstrap publishing instructions do not grant a full package
repository. Preserve those completed Receipts and the earlier HALTED metadata run.

A new review combines `_Apt-Repositories.rst`, one recursive tree response from
the official ros-infrastructure/ros-apt-source repository, and at most eight
source/key/build-policy blobs selected from that exact tree. The tree's returned
SHA fixes the snapshot; blob reads use the immutable Git object API and never a
guessed download URL. Reuse `plan_ros_apt_source_blobs` and
`inspect_ros_source_blob` in the repository adapter. Reject truncated trees,
duplicate/noncanonical paths, selected symlinks/submodules, wrong repository
URLs, oversized objects and changed blob bytes. Decode inert base64 only and
record Git identity plus SHA-256. Git object integrity alone does not prove ROS
repository signature trust. Deferred files remain explicit if eight reads are
insufficient; do not expand the session or call the evidence complete.

Compare actual URI/Suites/Components/Architectures/Signed-By declarations and
generated-source logic with Noble and the acquired candidate key. Identify any
environment substitutions rather than execute a build recipe or postinst script.
Inspect supplied key bytes offline in a private artifact-only GPG directory;
do not import a key into the host keyring or install ros-apt-source. Report key
rotation policy UNKNOWN unless the supplied source/policy states it explicitly.
Do not infer current deployment from a fingerprint or matching source key alone.

This provenance scope excludes repository TLS probes, InRelease/Packages/DEB
acquisition, installation, Docker and Live. Even an official source URI beginning
with http does not authorize a downgrade from the required verified HTTPS path.
Any resulting exact stable HTTPS origin needs its own valid transport and signed
metadata evidence before package closure or Runtime compatibility can pass.

## Signed official HTTP metadata review

The completed source/key session established the official generator URI as
`http://packages.ros.org/ros2/ubuntu`, Noble through VERSION_CODENAME, component
main and the embedded ROS2 key. The separately resumed offline analysis verified
the official and existing keys' self-signatures and identical minimal exports:
fingerprint `C1CF6E31E6BADE8868B172B4F42ED6FBAB17C654`, binary keyring SHA-256
`4a91c49af0d6f0016108b93698782b596c27ccd836937e18e0e36c3347dc602f`.
This does not authenticate an unobserved repository Release or fix HTTPS.

The user subsequently permits preparation of a new explicit HTTP metadata scope.
It is not a fallback inside an expired/failed HTTPS scope. No HTTP request is
authorized until its own exact review SHA is approved. Request only the official
InRelease and, after verification, one signed main/binary-amd64 Packages.gz entry
(or Packages when the signed gzip entry is absent). No redirects, alternate
origin, guessed hashes, DEB, installation or Docker are included. Report HTTP
transport without TLS/confidentiality; do not call it TLS VERIFIED. TLS bypass,
arbitrary mirrors and CA/DNS changes remain forbidden.

`verify_upstream_release` is the shared signature boundary used by the existing
exact-version lock and the new raw/gzip index verifier. It freezes supplied bytes
and uses gpgv in a fresh private directory. Require the pinned key digest and
primary/signing fingerprint, successful signature status without bad/expired/
revoked flags, SHA-2 signature digest, Suite/Codename noble, component main and
amd64. Reject missing/invalid Date, more than 300 seconds future skew, Date age
above seven days, expired Valid-Until and rollback below a supplied previously
accepted Date. Without signed expiry, record BOUNDED_AGE_NO_SIGNED_EXPIRY:
neither newest state nor exclusion of replay within that window is proven.
The first observation has no prior accepted ROS Date. System clock correctness
is an assumption, not an NTP verification. Never weaken age limits automatically.

`verify_upstream_packages_index` checks the exact signed size/SHA before bounded
gzip decoding and checks the plain signed checksum too when present. Record all
authenticated bridge candidates and their version/architecture/Filename/Size/
SHA/Depends/Pre-Depends/Conflicts/Breaks. It does not choose a newest version,
solve dependencies or grant execution. Reuse the existing APT solver/lock path
against the exact final OCI package state in a later scope. Incomplete ROS/Ubuntu
transitive rows, missing installed state or unverified ABI keep dependency closure
BLOCKED even if Release and Packages authentication succeeds.

## Release freshness recovery (offline, 2026-10-27)

The retained signed Release has Date `2026-10-06T09:01:08Z`, no Valid-Until,
and SHA-256 `db99881d367f1fd10ab83f1bd2e1faeac4acf8fdbccbcf4fad01f1b008af0776`.
At the failed request it was 20.988 days old. Its signature and Noble/main/amd64
identity are valid; the seven-day rejection is intentional. The upstream cause
of the older Date is UNKNOWN. One Release observation does not establish update
cadence, a server outage, a stale cache or an attack. Cached official source
documentation describes configuration/key package updates, not a Release schedule.

| Alternative | Evidence / decision |
| --- | --- |
| A: retain seven days | Remains the default for Managed and DEV_TEST; blocks this snapshot. |
| B: cadence-derived limit | Not selected: no authenticated cadence history is available. |
| C: exact historical snapshot exception | Proposed only for a single DEV_TEST metadata request, with explicit approval. |
| D: fresher official Release | Preferred for proving a newer state, but needs a new approved request; availability is UNKNOWN. |

`DevTestReleaseFreshnessException` bounds C to the Release digest and Date, the
trusted key digest/fingerprint, a run/session, a private output root, metadata-only
purpose, one Packages request and an approval window of at most 24 hours. This
window bounds the permission, not the acceptable age of arbitrary Releases.
There is no general 21/30-day age relaxation. The normal IntegrationApproval must
approve the policy content hash and exact review SHA, in addition to normal
session/tool/termination grants. REQUESTED is not approval. Managed rejects the
exception, and the shared maximum-age parameter cannot exceed seven days.

An exception never bypasses signature, SHA-2, key, platform, future Date,
signed expiry, index hash/size or previously accepted Date rollback checks.
The result is `PINNED_HISTORICAL_DEV_TEST_EXCEPTION`, not proof of freshness or
the newest state. An attacker may still replay exactly this approved historical
Release or deny its Packages file; pins prevent substitution, not historical
vulnerabilities, omitted later updates or denial of service. First-observation
rollback history and system-clock correctness remain explicit assumptions.

Before any future Packages dispatch, the executor must commit the Critical Audit,
validate normal grants, then call `claim_devtest_release_exception`. Its exclusive,
fsynced claim persists across restart and failed requests, with no reset or retry.
Use a held directory descriptor and verify its inode; refuse symlinks, reused
claims and nonprivate output roots. Claim persistence failure blocks dispatch.
Offline re-verification of bytes is not a new download. This helper is not wired
into the old HALTED controller: it must not implicitly change that scope.

`inspect_upstream_release_signature` provides cryptographic/platform evidence
without freshness acceptance. Index verification still calls the full policy
boundary; signature-only inspection cannot authorize acquisition. A future
integrated executor/review must bind policy, input files, code, request, budget,
Receipt/Audit restoration and cleanup before an exact SHA approval is requested.
No new network request, policy grant or claim is created by this recovery.

## Exception consumption controller (offline integration, 2026-10-27)

`porting.ros_metadata_session` now supplies that new orchestration boundary over
the existing release/index verifier, IntegrationApproval and PersistentAttemptAudit.
The old artifact controller and HALTED session are preserved unchanged. A review
and an external grants file are required; REQUESTED rows are never auto-approved.
The exact review SHA, scope hash, implementation hash, pinned curl binary,
bound inputs and expiry are checked before a fresh private output directory is
created. Any existing output root blocks restart, including partial failures.

The review binds four grants: SESSION_OPEN, INVOKE_TOOL for the full metadata
scope, INVOKE_TOOL for the exact freshness-policy hash, and TERMINATE_AGENT.
They can be approved together with one exact review SHA. No exception can reach
Managed: its contract is DEV_TEST-only and the shared Managed check remains seven
days. The proposed 24-hour approval window does not label the old Release current.

Execution order is: durable session claim; SESSION_OPEN Critical COMMIT; local
Release/key verification; signed index path/size/hash comparison; INVOKE_TOOL
Critical COMMIT; exclusive freshness claim and file/parent fsync; durable request
reservation; EXCEPTION_CONSUMED Critical COMMIT; recheck grants/inputs/deadline;
one exact curl request. Any failed dispatch consumes the request. No new
InRelease GET, retry, redirect, alternate path, DEB, APT or Docker is included.
Proxy/CA environment overrides are rejected without logging their values.

The response stays `.part` until signed compressed size/hash, bounded gzip,
plain-index checksum and package records are verified. Use the existing parser
to record bridge candidates and conservative reachable dependency records,
including all alternatives/versions and unresolved providers. This inventory is
not APT resolution: Ubuntu/virtual providers, version constraints, exact OCI
installed state, conflicts and ABI remain unverified. No automatic upgrade or
dependency LOCKED result is produced.

After termination Audit, finish WAL/FULL storage with the 30-second checkpoint
finalizer; verify stored count/hash chain; store exclusive Ledger/Receipt files
with evidence hashes; restore them in a separate process. Ledger/Receipt use
`RECORDED_PENDING_INDEPENDENT_RESTORE` until the immutable final assessment reports
the result. Their existence alone is not success. Any Audit, checkpoint, Receipt,
preservation or restoration failure prevents index VERIFIED. Synchronous Audit
has no pending event queue and retains the five-second Critical deadline.

The CLI is `python -m adaptive_agent_harness.porting.ros_metadata_session
--review <exact-review-path> --review-sha256 <approved-sha> --grants <operator-grants>`.
Passing the review's REQUESTED grant templates fails before any request. Unit
fixtures inject transport/signature boundaries; their synthetic package rows are
not real ROS package versions or a completed Dependency Lock.

## Installed-state and dependency comparison

The acquired signed ROS snapshot contains bridge
`1.0.24-1noble.20260920.234644` for amd64, DEB metadata SHA-256
`b3b13a1b621b352b799d9d2981c9508cd37e4af4d7ab2ecec2687822f93ae761`.
Retain that acquisition's Receipt/Audit/Ledger and consumed exception. Offline
comparison of retained bytes is not another request or session activation.

`porting.bridge_dependencies` reuses the Deb822 parser and the existing system
python-apt relation implementation (epochs, revisions, tilde, alternatives and
versioned Provides). It loads no APT cache, installs nothing and does not change
the project venv or sys.path. A missing backend blocks analysis. It inventories
candidate requirements and both directions of Conflicts/Breaks; the existing
isolated APT solver remains mandatory for a selected installation plan. Candidate
versions, records, edge counts and bytes are not an exact new-package set.

`DebianInstalledSnapshot` distinguishes complete IMAGE_DPKG_STATUS, incomplete
IMAGE_PARTIAL_QUERY and HISTORICAL_BUILD_STATUS. An incomplete query does not
prove absence or full provider coverage. A historical build database or another
image cannot satisfy the target's installed-evidence gate. Versioned requirements
are not satisfied by an unversioned Provides or the provider's own version.
Foreign architecture and unresolved Multi-Arch selection stay UNKNOWN. Prepared
candidate records have a canonical content hash and explicitly UNKNOWN ABI;
their verifier never promotes them to an installable lock.

The saved 16-H probe has ten installed rows and three explicit absences for the
accepted image. Its successful type-support imports remain reusable observations.
The separate 1,413-row status is build-environment history, not full final-image
inventory. Already installed sensor_msgs without a versioned constraint can be
reused despite a different repository build timestamp. An old libprotoc-dev
candidate's exact protobuf constraint fails while another authenticated updates
candidate satisfies it: this is candidate-choice evidence, not a required
downgrade or proof the entire Runtime is incompatible.

The original 71 unresolved ROS-index names all have provider candidates in the
retained, signature/hash-verified Noble main/universe metadata. This proves
historical metadata providers, not present DEB availability, complete transitive
resolution or which providers the Runtime already has. Use `iter_deb822_file` to
scan large retained indexes with a bounded record buffer. Do not fetch new
metadata merely because a ROS-only inventory omits Ubuntu packages.

For the missing full image evidence, `scripts.prepare_bridge_inventory` prepares
a new inactive review without calling Docker. It reuses the existing Camera
probe runner's ownership checks, Balanced Watchdog, Critical COMMIT gates,
cleanup and separate-process restoration. The new READ_ONLY_INVENTORY_V1 branch
mounts only a read-only 0555/0444 support copy; it has no /artifacts RW mount,
compile, image export/build, APT, network or sensor/Agent execution. The guest
`--installed-status` mode reads and hashes the actual /var/lib/dpkg/status and
inspects selected ELF/SONAME/DT_NEEDED/RMW/type-support evidence. It does not run
the helper or open fixture video. Account for the full status in a bounded
32MiB log limit; the old 1MiB Docker command default is insufficient.

The prepared scope permits one container/one probe, CPU2/RAM3GiB/no swap/PID128,
network none, read-only rootfs and UID/GID65532; container150s/session215s and
strict five-second Critical Audit remain. Inspect the exact immutable image
before and after execution; preflight current resources and support permissions.
No actual OCI query is authorized by preparing this review. A new exact SHA
approval is required. Only after full status and an isolated APT solution agree
may exact new DEB counts/bytes and a final Lock be reported. Derived image,
installation and Bridge communication need subsequent explicit scope and ABI
evidence; static compatibility alone does not prove a running Bridge.

## Cached isolated APT resolution

`apt_repository.write_cached_solver_configuration` extends the existing private
APT state boundary for metadata-only simulation before DEBs are acquired. Supply
the actual accepted-image dpkg status and hash-verified, previously authenticated
ROS/Noble indexes. Streaming copies seed independent lists/cache/status/config;
host sources, preferences, hooks and installed state are excluded. Pin every
existing version and use `apt-get --simulate --no-remove --no-upgrade` without
Recommends. A private HTTP method advertises capabilities but rejects/logs every
acquisition URI and has no network implementation. Any acquisition attempt fails
acceptance. Do not use this configuration for installation or metadata updates.

APT's `--no-download` additionally requires payload archives even in simulation;
it is inappropriate for metadata-only resolution. Simulation plus the rejecting
method provides the no-acquisition boundary. Native APT dependency targets must
match the CLI plan and prove zero broken dependencies, replacements or removals.
`parse_new_install_plan` rejects existing-package changes and foreign architecture
actions even if APT proposes them. Reuse `validate_package_install_plan` (also used
by the existing signed local repository validator) for exact package/version
equality. Preserve failed diagnostics rather than replacing them with the final
plan. All-package versions use their version architecture (`all` or `amd64`),
not the cache package's native architecture, when joining installed evidence.

For this retained snapshot, actual `python3` declares `Multi-Arch: allowed`;
native APT proves `python3:any` satisfaction instead of a manual UNKNOWN override.
A final dependency lock binds selected signed records, source index hashes,
actual-image status, existing reuse and native dependency edges. It is a lock of
historical metadata, not a claim of current remote availability, acquired DEBs,
Bridge ABI success or permission to install/build/run. Preserve Managed freshness
policy and obtain separate exact scope for payload acquisition and derived OCI
validation. Phase 6A remains BLOCKED/INCONCLUSIVE.

## Locked payload acquisition and derived runtime review

`scripts/prepare_bridge_runtime_review.py` prepares one integrated inactive
DEV_TEST scope from the exact 13-package Lock. It performs no network or Docker
query and never changes grants to APPROVED. The new review binds URLs, per-file
byte limits and hashes, source/control checks, guest code, tool hashes, the actual
base status, image configuration/rootfs evidence, Helper identity, output paths,
new IDs and independent PREPARED Ledger. Require the new exact review SHA and
SESSION_OPEN, CONNECT_NETWORK, INSTALL_ENVIRONMENT, BUILD_IMAGE, INVOKE_TOOL and
TERMINATE_AGENT grants; earlier metadata/inventory permissions do not cover it.

Reuse existing bounded Docker/host observer, Critical COMMIT Barrier, WAL/FULL
Audit, local signed APT repository, no-replace artifact publisher and independent
Receipt/Ledger restoration. The scope fixes sequential single HTTP requests
under the official Source, without redirects/retries or alternative mirrors.
Verify actual SHA/size and dpkg control before publication/installation. Preserve
failed partials. `bridge_integration.publish_deb_artifact` fsyncs and publishes
without overwriting; a verified existing artifact suppresses another request.
New local repository signing authenticates only the derived index; upstream
trust remains bound to the retained official signed metadata and fixed Lock.

Use a bounded network-none root install container over the local immutable base;
no privileged mode, Docker socket or host RW mount. Reuse the Phase 13 guest APT
configuration and exact install-plan/delta validation. Temporarily deny service
startup and restore the previous policy file. Preserve all existing packages and
files under the accepted /opt runtime prefixes. One owned stopped-container
commit creates a separate image without exporting/unpacking the large base.
This is an explicit new image-creation operation, not a COPY-only Buildx claim.
Restore the base runtime User/WorkingDir/Entrypoint/Cmd; the only reviewed Env
change is the actual installed Gazebo vendor library directories before the base
LD_LIBRARY_PATH. Require original layer-prefix lineage, new image/config and OCI
Manifest digests. Commit daemon work is observed, not claimed to have container
cgroup enforcement. Base image and failed derived images/evidence are preserved.

One read-only UID65532 derived-image container checks the exact installed set,
ELF/SONAME/DT_NEEDED, ldd, CDLL, Image/CameraInfo type support, RMW and the Bridge
`--help` normal exit. This verifies loader behavior only, never Image traffic or
Vision Agent E2E. The future camera plan remains 384x288, 30 FPS, 120 frames,
64MiB and requires separate Live permission, actual input and Agent evidence.
The integrated review allows 13 requests/6,094,950 bytes, one install container,
one commit and one ABI container, 15 minutes total, CPU2/RAM3GiB/no swap/PID128,
single concurrency, Network none in guests and no automatic retry. All success
claims wait for ownership cleanup, durable Audit and separate-process restore.

## Safe-path import recovery with retained DEBs

The first integration session downloaded/control-verified all 13 locked DEBs,
then HALTED before APT: Base `PYTHONSAFEPATH=1` excluded `/opt/harness` from
`sys.path`, so importing its sibling helper by name failed. Preserve that session,
its 54-row Audit, receipts, ledger, command logs and all downloaded files.

The guest now loads only the fixed sibling helper path. It holds an O_NOFOLLOW
descriptor, requires a regular single-link 0444 file under the 0555 support
directory, verifies the reviewed helper SHA and stable identity, and executes
those verified source bytes with an explicit module origin. It never disables
safe-path, changes `sys.path`, uses CWD imports, or falls back to another module.

Prepare recovery with `prepare_bridge_runtime_review.py --reuse-debs DIR`. Verify
the exact old 13 payloads/control fields and bind the HALTED records. The new
session has zero network requests/download bytes and no CONNECT_NETWORK grant.
It creates a new local signed repository from retained DEBs. A separate owned
30-second import preflight uses the same `/usr/bin/python3 -B -u ... install`
guest argv, UID/GID0, network-none/cgroups, guest bind destinations and rootfs
policy as installation. Its support copy has identical script/helper/Lock/plan
bytes and modes; only the sealed intent file, source-copy path and container
name differ. `IMPORT_PREFLIGHT` returns after verifying import and the existing
exact package plan, without APT or installation. `EXECUTE_STAGE` performs the
same checks immediately before real installation. ABI uses UID/GID65532 and
read-only rootfs, and repeats its own import/security gate.

`run_bridge_runtime_review.py` reuses the prior operator controller's bounded
commands, persistent WAL/FULL observer, critical barriers, immutable claims,
owned-container cleanup and separate-process restoration. It dispatches only
the reviewed zero-network recovery scope after five exact grants: SESSION_OPEN,
INSTALL_ENVIRONMENT, BUILD_IMAGE, INVOKE_TOOL and TERMINATE_AGENT. Budgets are
one import preflight, one install, one commit and one ABI container, sequential
within 15 minutes. Failed dispatches count; HALTED claims cannot resume/reset.
Install and ABI result gates reject import-only, partial or mismatched evidence.

Host `/usr/bin/python3` safe-path regressions and parsed mount/UID fixtures are
offline evidence. They do not prove actual container UID/mount/rootfs equivalence.
That preflight, installation, image creation and ABI remain NOT_TESTED until a
new exact SHA approval. No Live VERIFIED verdict follows from import success or
mock tests alone. Camera/video/Agent execution stays outside this scope and
Phase 6A stays BLOCKED/INCONCLUSIVE.

## Existing installed layer / exact OCI config recovery

The approved safe-path session completed the real import preflight and exact
13-package installation (1388 to 1401 packages, zero upgrades/removals, 18712
prior runtime files preserved), but HALTED after commit configuration validation.
The stored Docker command requested `ENTRYPOINT []` and `CMD []`; stored inspect
still shows `/usr/bin/python3` plus the installation script arguments. Base has
no Entrypoint/Cmd. This proves the configuration restoration failed; it does not
prove a particular Engine implementation bug without further execution evidence.
The old image, HALTED ledger and 156-row Audit remain immutable and unaccepted.

Reinstallation is unnecessary for config repair. The selected method B uses one
new authorized read-only source export, existing bounded `local_oci` staging and
`OCIIOControl`, rewrites metadata in a NEW owned layout, then loads a new image.
Method A (reuse the layer through the same metadata rewrite) has the same content
semantics; the old stopped install container no longer exists. Method C repeats
APT without fixing configuration semantics and is rejected. No Docker commit
merge is used. Export is an I/O cost of accessing locally installed layer blobs,
not a base rebuild. No layer decompression/recompression or new filesystem layer
is allowed. Existing compressed layer SHA256 and config rootfs diff_ids must be
identical. This avoids reinstallation, not all large-file I/O; actual PSI and
Docker export/load cache effects remain unverified and retain the stop boundary.

`bridge_runtime_config` restores all Base Config fields, including optional or
unknown fields, StopSignal/Healthcheck/Volumes/ExposedPorts/Labels. Only the fixed
installed vendor LD_LIBRARY_PATH and new session ownership label may change.
Null/absent versus empty Entrypoint/Cmd lists are semantically empty; nonempty
installer commands are rejected. Architecture/OS, original layer prefix, exact
source RootFS, new manifest/config digests and all runtime config fields must
pass before the single ABI container starts. Old tags/images are not replaced.

`prepare_bridge_config_review.py` prepares four REQUESTED grants (SESSION_OPEN,
BUILD_IMAGE, INVOKE_TOOL, TERMINATE_AGENT) for the existing controller's new
config-recovery branch. It has zero installation/download authority and binds
the old installation and current implementation separately. Proposal: one source
export (300s), one config repair with bounded I/O (1800s at <=8MiB/s, <=1MiB
buffers), one load (180s), one readonly ABI probe (90s), 45 minutes overall and
one concurrent container. Each archive <=2GiB; at least 8GiB free disk under the
unchanged Balanced policy. Container CPU2/RAM3GiB/swap0/PID128/network-none remain
hard limits. Daemon export/load and staging are Watchdog-observed, not claimed
hard-cgroup-limited. No automatic retries; partial archives and unaccepted images
stay quarantined on failure. Managed thresholds and its 5-second policy remain.

The ABI guest verifies the exact 1401-package status against the prior successful
status SHA, all 13 versions and `dpkg --verify` for those 13 packages, followed by
Bridge executable/library ELF, DT_NEEDED, SHA256, ldd/CDLL, Image/CameraInfo type
support, RMW and `--help` exit. dpkg file checks are database MD5 checks, not
all-file SHA256 verification; preserved OCI blob hashes bind unchanged installed
content. Real image file checks remain NOT_TESTED until new exact approval.
Critical COMMIT barriers, queue drain, checkpoint, hash chain, row counts,
Receipt/Ledger independent restore and owned-only cleanup gate all Live verdicts.
Camera traffic and Vision Agent processing still require separate Live approval.

## Personal Bridge goal delegation and bounded recovery

`BRIDGE_CONFIG_AND_ABI` is an opt-in personal DEV_TEST goal, not a replacement of
Managed approval or the previous single-attempt receipts. A new exact master
review and four explicit grants activate `BridgeGoalAuthority`, which reuses the
existing `SimulationDevelopmentAuthority` append-only SQLite hash chain.
`BridgeGoalSessionScope` binds project, original Base/installed image, fixed Lock,
immutable safety code, mutable guest/controller/OCI code, protected parent
records, absolute expiry, zero downloads/installations/cost, CPU2/RAM3GiB/swap0/
PID128/network-none and concurrency1. The proposal is at most 90 minutes, 5 image
attempts/export reservations and 5 probe reservations, including failures. These
values confer no execution permission until this exact master SHA is approved.

`session-activation.json` is exclusive and durable: loss of the SQLite file cannot
reset an activation. A pending attempt blocks another dispatch after restart.
Wall/monotonic time and boot ID prevent resetting the 90-minute budget. Master
safety/parent hashes are checked on each reservation; an extra source module is
not silently accepted. Ordinary retries require a different code revision,
different cause/rationale and new passing regression evidence for that revision.
The authority then records the reservation and scoped per-attempt four grants
before the existing controller runs. Each attempted image/probe slot is charged
pessimistically; actual step counts remain in the separate execution receipts.
An incomplete controller result remains pending/protected, never presumed safe.
Audit/ownership/cleanup/integrity/pressure/unknown errors HALT the master. No
HALTED session is reactivated or automatically renewed. Only reviewed mutable
files may change; safety/approval/Audit policy changes require separate review.

The 8.416s failure ran the strict Writer without a personal durability policy,
without batch delay and without accepted-record recovery. The late transaction
was correctly counted as stored, but the Writer then returned, leaving ten
accepted records in Queue. The new goal path wires the existing persistent
WAL/FULL Writer with `DevTestAuditDurabilityPolicy`, one-second batch window and
accepted-record drain. Critical barriers still require the exact transaction's
real COMMIT within 5s. A prior late Operational prefix cannot by itself invalidate
a later timely Critical receipt. Operational recovery is bounded to 15s;
Finalizer remains 30s. Late COMMIT and on-time completion are reported separately.
A true Writer failure still latches failure while draining already accepted
records; no uncertain transaction is replayed. Queue overflow/rejected events,
uncommitted records, chain mismatch or failed finalization cannot yield success.
Managed's 5s behavior and scope remain unchanged. This reuses the existing
personal policy; it does not grant tolerance to arbitrary Managed callers.

`bridge_stream_export.py` reuses the pinned read-only local Engine image GET,
2MiB/s backpressure, 16MiB incremental fsync/cache return and 2GiB bound in an
owned cancellable child. This replaces daemon-controlled `docker save --output`
I/O, not the underlying local image serialization. Once a complete source layout
has been staged/hash-verified and its owning attempt settled cleanly, subsequent
ordinary-error attempts bind its file identities and verify its layer hashes
freshly without another source Export. Neither historical partial archive is
eligible. A private fork attempts Linux reflink, with observed bounded-copy
fallback where unsupported; source files are never hardlinked, changed or
symlinked into output. This removes repeated daemon Export/serialization and
layer decompression/recompression; fresh verification and a fallback private copy
still cost I/O. No claim of zero copies or verified PSI improvement is made.
Initial free disk must be >=16GiB; Balanced thresholds remain active throughout.

Prepare once with `python -m scripts.bridge_goal_session prepare OUTPUT`. After
exact master approval, the coding agent invokes `... attempt REVIEW --sha256 SHA
--approvals GRANTS --regression CURRENT_REGRESSION --rationale CAUSE_AND_CHANGE`.
The coding agent performs analysis/edit/tests between ordinary failed attempts,
without asking for another per-attempt user approval inside the valid goal
scope. The CLI does not generate code, fabricate approvals or autonomously renew
expired/protected sessions. Goal completion still requires actual Config/image/
ABI evidence, exact original installed status, stored rows/Writer agreement,
Queue0, checkpoint, hash chain, independent Receipt/Ledger restore and owned-only
cleanup. Camera/PX4/Vision Agent Live remains outside this goal.

## Read-only archive graph and range-based Bridge recovery

The first goal attempt's source Export completed (1,077,648,896 bytes, stream SHA
2f17df734787bc8201eff2aecd4bbbd6696b0fb438a681ce186d4efd68b7f8e0).
Its next staging copy stopped at host Memory full PSI10.71% under the unchanged
10% policy. The original goal stays HALTED. Audit1057/1057, Queue0 and independent
restore were successful; no reason exists to redesign that Writer again.

`verify_oci_archive_graph` extends the existing quarantine inspector to validate
all archive bytes, every blob digest/descriptor size, the exact source Manifest,
Config, amd64/linux, diff_ids and original Base prefix, without extraction or
layer writes. Hash/size/identity errors block reuse. A verified graph allows
read-only archive-range reuse, not execution or retroactive success of a failed
session. The original file is opened O_NOFOLLOW, single-link, with dev/inode/size/
mtime/ctime/mode/owner checks. Full verification reads are bounded to <=4MiB/s
with cache advice; the recovery diagnostic selects2MiB/s and keeps Balanced
protection active. No namespace, Docker, CA or host memory settings are changed.

`bridge_archive_metadata` creates new Config/Manifest/index JSON only. The
approved Base settings and vendor library path contract still apply; old layers
are referenced by verified offsets/sizes in the original archive.
`pack_bridge_archive_ranges` reads those held immutable ranges, checks each layer
SHA again while writing the one necessary Load tar, and hashes output inline.
There is no intermediate full layer tree, private fork, decompression,
recompression, new source Export or separate full rehash pass. A16MiB incremental
fsync/cache-return bound prevents accumulating an entire large output layer dirty
before synchronization. Original blobs, images and failed records stay intact.
Metadata file-set/digest/graph checks precede output creation. No unsafe link or
path-based extraction is used. Interrupted output stays unverified and cannot
be loaded. Pack fixtures are offline; real Load/ABI still need new approval.

A new goal can be prepared with `scripts.bridge_goal_session prepare OUTPUT
--archive-proof PROOF`. The full proof is an immutable master input,
`input_archive_proof` is bound in the goal scope, max_exports=0, and per-attempt
review contains `verified_archive`. The existing controller bypasses Export,
staging and private fork for this branch, checks the source image/RootFS against
the proof, generates metadata and packs once before Load/ABI. The authority
charges no Export slot for that branch and rejects an unbound archive proof.
It remains an independent new goal, never renewal/reset of the HALTED one.

Linux evidence only establishes association between copying and PSI: shared
init.scope file cache grew while anon and the execution process RSS stayed near
constant; its memory.high/max were not finite in the subsequent read-only probe.
Shared cgroup peak is a lifetime value, not this job's RAM peak. Current process
competition/meminfo cannot prove historical attribution to WSL, reclaim, swap or
another process. Missing historical dirty/writeback counters and per-process
attribution remain UNKNOWN.

`assess_staging_pressure_window` compares a future candidate (same10% threshold,
>=2seconds and>=3 consecutive observations, bounded gaps) with immediate OOM,
critical available RAM and Swap-growth protection. It is an offline diagnostic
and is NOT wired into any active policy. PSI avg10 is already a rolling metric;
one final high sample is INSUFFICIENT_WINDOW_UNKNOWN, not evidence of a harmless
transient. Managed and all historical/next proposed goal safety thresholds remain
unchanged. Any actual policy change requires a separately reviewed new session.

## Docker Load recovery: new session only

The archive-range attempt completed its 1,077,647,360-byte repaired tar without
staging/decompression (pack full PSI max0.57%). Docker Load then hit full PSI14.15%
after7.74s and was cancelled with CLI143. OOM0, MemAvailable8,169,869,312 bytes;
Audit1044/1044, Queue0, Critical3/3, checkpoint/independent restore passed.
The original HALTED verdict and authority are immutable history. A terminal high
sample does not establish that the pressure was transient. Historical dockerd/
containerd RSS, private cgroup state, and Windows-side WSL allocation were not
captured, so the underlying reclaim/import cause remains UNKNOWN.

`verify_bridge_load_archive` checks a completed pack against its prior inline
whole-archive SHA, exact metadata, Base runtime configuration, unchanged source
layers and diff_ids. It creates a separate read-only proof without extracting or
repacking layers. This is generated archive acceptance, not Engine acceptance.
The original artifact owner label and tag are explicitly bound to the new scope;
the new session has its own execution identity/Receipt and never takes over the
old authority. A pre-existing target tag blocks Load; no old tag is overwritten.
The controller rehashes the complete prepared archive graph before Load, holds
identity checks, and reuses its Config/Manifest. No Export/install/config rewrite/
compression/output-tar copy is needed. Actual image Config/Manifest/RootFS,
installed files and ABI are still checked after Load.

`prepare --archive-proof SOURCE_PROOF --load-artifact-proof COMPLETED_PACK_PROOF`
proposes a NEW exact goal contract. Its `load_memory_policy` is opt-in and bound
by the authority to the per-attempt review. Existing goals and Managed defaults
retain immediate PSI decisions. Only during the bounded Docker Load command:
full PSI>10% emits an Operational warning, >=3seconds AND>=3 consecutive samples
stops, full PSI>=20% stops immediately, and some PSI>20% still stops immediately.
Gaps>1.5seconds fail closed. OOM, missing/reset OOM evidence, critical RAM<1GiB,
Swap growth>512MiB, disk/identity/CPU violations remain immediate; RAM<2GiB for
3seconds remains protected. All sampling/Audit failures keep their prior bounds.
The3second candidate reuses the existing Balanced low-memory duration, and the
20% emergency ceiling matches its existing some-PSI ceiling. These are conservative
proposal constraints tested with fixtures, not a measured proof that Load is safe
or will complete. PSI avg10 already averages a window; do not retroactively clear
the14.15% failure. Leaving Load restores immediate protection, even if that blocks
subsequent ABI. Live policy acceptance requires a fresh exact user approval.

Load observations include visible dockerd/containerd/docker RSS/HWM/Swap, process
starttime, readable per-process I/O and cgroup memory.current/peak/stat/events/
pressure/io.stat. Missing permissions or vanished processes are UNKNOWN/errors;
no fabricated zero RSS or job-specific attribution to shared cgroups is allowed.
Diagnostics are bounded and recorded with HOST_SAMPLE without touching the Audit
Writer implementation. Daemon limits are NOT hard-enforced by ABI container
CPU2/RAM3GiB/PID128 flags. No daemon restart/config change, global cache eviction,
admin privilege, external network or foreign-resource change is authorized.

Retaining `docker image load --input` is the smallest reviewed path. A directory
layout is not an input to this controller's tar loader; the older Buildx local OCI
provider is a different execution path. Identical digests permit content-store
deduplication but do not prove that Engine import skips reads, hashing or unpack.
Direct socket/stream throttling and daemon cgroup isolation would add cancellation,
ownership and enforcement changes; they remain unimplemented alternatives. Do not
claim a reduction in daemon Load pressure from removing the prior pack step.

## Load bypass: virtual layers and explicit existing-image ABI

`oci_rootfs.inspect_archive_rootfs` consumes only verified immutable archive blob
ranges. Each compressed hash and complete uncompressed tar DiffID is checked.
Files are hashed in chunks; mode/uid/gid, symlinks, special-node metadata and
whiteouts are data in a virtual index. No extractall, host links, chown, device
creation, mount, namespace or payload execution occurs. Whiteouts affect lower
entries only; opaque markers retain current-layer additions. Hardlinks capture
content before later-layer replacement. Unresolved parent aliases, escapes,
missing hardlink targets, metadata conflicts, count/expansion limits and pressure
fail closed. Prefix-limited ELF decoding reuses the existing dynamic-tag and
virtual image-link contracts; unsupported ELF/string bounds remain UNKNOWN.
Static path resolution does not establish symbol-version/relocation/dlopen ABI.
Authenticated local13-DEB payloads can be compared by SHA256 and metadata against
the resulting virtual files without extraction or installation.

Standalone bwrap/unshare execution is NOT implied by executable presence or a
nonzero user-namespace count. UID/GID mapping, readonly RootFS materialization,
network/process cleanup and delegated CPU/RAM/PID controls require actual new
approval and proof. Read-only feature discovery never creates a namespace.

The existing installed source image618db741... already contains the Bridge
layers; its failed installer Entrypoint/Cmd configuration does not require another
Load to probe those files. `prepare_bridge_direct_abi_review` reuses the existing
safe-path support files/ABI reader/Lock/controller/Audit/cleanup. Its new exact
`BRIDGE_EXISTING_INSTALL_DIRECT_ABI_PROBE` contract requires three explicit grants:
SESSION_OPEN, INVOKE_TOOL, TERMINATE_AGENT. There is one90second readonly ABI
container, session900seconds, CPU2/RAM3GiB/swap0/PID128/network none. The source
ID/digest, original Base prefix, virtual DiffIDs,13-package evidence and expected
Env must match. Actual created container Image/User/WorkingDir/Entrypoint/Cmd/Env
are checked before start. Installer Cmd is overridden explicitly with the ABI
reader; no original image/config/tag is mutated or accepted retroactively.

This path uses an explicit personal900second watchdog class with unchanged
Balanced immediate PSI10/20 and the existing5/15/30 WAL/FULL Audit policy. It does
not consume a HALTED goal or enable the Load warning policy. No Export, Load,
repack, install, image creation, camera, PX4, Vision Agent, standalone namespace or
host privilege change is in its scope. Result evidence identifies the probed
existing image separately; successful ABI loading would not imply a newly accepted
derived image or standalone materialized-RootFS runtime. The independent receipt/
SQLite restore and owned-only cleanup remain mandatory before any Live VERIFIED.

### Pinned Bridge usage/ABI completion recovery (2026-10-28)

The one approved direct probe is HALTED and consumed; it is never reopened.
The authenticated `ros-jazzy-ros-gz-bridge=1.0.24-1noble.20260920.234644`
parameter_bridge SHA256 `c913a164072ee795bad4f7598d2a8b945e24723e20461cc2941fbbb091980c80`
printed usage for `--help` and returned 255. Offline disassembly of that exact DEB
shows usage branches returning -1. This is a usage-path contract, not proof of
normal bridge service termination, argument support, or camera communication.

The guest permits that nonzero usage result only for the exact version, binary,
observed stdout SHA256, and recognized rcl warning lines. Arbitrary exit255,
missing libraries, RMW/type-support failures and timeouts still fail closed.
Each ABI command emits a flushed, sequential SHA256-bound JSON record to captured
stderr containing argv, exit, stdout/stderr, monotonic duration and verdict. The
host retains these records and a failed ABI result before raising on guest exit.
Image/CameraInfo and RMW are separate commands. Legacy zero-exit result contracts
remain readable; a new255 result also requires every mandatory stage.

New source hashes require a new exact review/session before another Docker probe.
Old review support files, receipts, audit databases and exhausted ledgers are
preserved. No installation, image repair, helper compile or Live traffic is
required to perform this offline repair. RootFS/image Config acceptance and
Camera E2E remain separate UNKNOWN/BLOCKED conclusions.
