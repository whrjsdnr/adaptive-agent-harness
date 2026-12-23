# Phase 16-K: real CPU Vision standalone preparation

Reuse the existing Agent registration, HarnessSpecificationGenerator,
ContainerHarnessBuilder, PortingManager, VisionFileInputAdapter, native output
collector and SQLiteHarnessStateStore. `scripts.prepare_vision_standalone` is an
offline composition of those components, not a Runner or execution authority.
The generated package retains its pending-validation/blocked state.

The unchanged user CLI is `/opt/agent/src/main.py`, with baseline mode,
`--no-display`, `--duration 0` (EOF), the sealed input AVI and the unchanged
384x288 zone file. No mock-detection/preview/dry-run/backend substitution is
permitted. An outer reviewed timeout is still required. CPU2/RAM3GiB/PID128
are proposed limits, not measured Agent minima or edge-device fitness.

The Phase16-J dependency/decoder readiness does not cover the real Agent pins:
pandas2.2.2 and matplotlib3.8.4. Existing image RootFS metadata identifies
pandas3.0.6/matplotlib3.11.2; the previous strict pandas check also failed. Static
versions are not represented as successful imports. Local matching-version
installed distributions have CP310 native tags and do not establish CP312 ABI.
Keep strict runtime checks in both the ROS reader and standalone child launcher.
Never promote a newer/static/other-image/host version into satisfied OCI evidence.

The existing native collector reads `results/runs/<run-id>`; aggregate CSV and
metrics at `results/` are not additional Run directories. The launcher uses the
existing `collect_vision_result` implementation, preserves zero events, and
retains its not-execution-proof flags. Joining real process/receipt/identity/
resource/cleanup evidence and a separate-process SQLite restore is required
before real standalone VERIFIED claims. Mock process tests certify only this
collection boundary.

The prior temporary AVI was deleted during successful Phase16-J Cleanup. The
offline preparer regenerates it through the same bounded adapter and requires
exact bytes/size/SHA agreement with that OCI decoder proof. This staged input
is a synthetic fixture, not camera reception or Agent acceptance. It remains
sealed for a later explicitly reviewed file mount.

Before an executable review, obtain and verify exact compatible CP312 dependency
artifacts and their transitive requirements. Do not download/install or reuse a
HALTED session to do this. The current preparation performs zero Docker/Agent
executions and cannot emit real run results. New Agent scope, input/source/
package/image/payload hashes, native mounts, content approvals, resource policy,
Audit barriers, timeout and owned cleanup must be bound to a fresh approval.
Actual Agent output, Gazebo Camera E2E, original image Config acceptance and
full-lifetime resource measurements remain unverified. Phase6A remains
BLOCKED / INCONCLUSIVE.

## Dependency closure and official metadata review

Reuse EnvironmentDependencyResolver for the candidate graph. Original CP310
pandas/matplotlib METADATA may describe constraints but cannot establish a CP312
Wheel or native ABI. Selected metadata read from the old verified archive must
match the virtual RootFS index byte hashes; streaming reads retain the archive
identity, bounded buffers, cache advice and the existing OCIIOControl rate limit.
No extraction of native libraries, Export, Load or image mutation is implied.
Ubuntu egg-info/dpkg dependencies must remain distinct from upstream Wheel
Requires-Dist; in particular dateutil's python3-six/OS tzdata dependencies are
not a newly approved Python tzdata distribution.

The local pytz/tzdata candidates are purelib py3-none-any, not CP310 extensions.
RECORD/file/content checks are local consistency evidence. Future reuse requires
exact payload/provenance approval and runtime validation; no host venv mount or
automatic source approval follows. Missing source bindings keep the candidate
resolver UNKNOWN rather than an installable dependency Lock.

`scripts.vision_dependency_metadata prepare` prepares one new exact DEV_TEST
review for only two fixed HTTPS documents: PyPI pandas2.2.2 and matplotlib3.8.4
version JSON. Execution requires SESSION_OPEN, CONNECT_NETWORK, INVOKE_TOOL and
TERMINATE_AGENT grants bound to the review SHA. Requests are reserved durably
before dispatch; a fresh exclusive output claim blocks restart/reuse. No retry,
redirect, insecure TLS, implicit proxy/config/CA override or response-derived
additional request is permitted. The bounded curl8.5 transfer stops at4MiB,
45seconds per document/300seconds per session, and partial files are preserved.
The standard WAL/FULL Audit sink, Critical5second barrier, checkpoint, receipt
hashes and independent read-only restore are reused. This is a host metadata
operation, not OCI resource-limit or runtime verification.

The selector checks fixed identity, Requires-Python, a unique non-yanked CP312
manylinux x86_64 Wheel candidate, official files.pythonhosted.org URL, size and
publisher SHA. It never downloads that Wheel. Metadata acquisition alone does
not verify original METADATA/RECORD, licenses, startup hooks, content policy,
full transitive closure, OCI ABI or Agent output. Those require subsequent exact
artifact/payload/native-mount/content/runtime approval after hashes are known.
Pydantic's exact existing approval is never widened to new files or environments.

## Exact pandas/matplotlib Wheel acquisition

`scripts.vision_wheel_acquisition prepare` binds the two saved publisher JSON
selections, original evidence hashes, candidate metadata, implementation, curl,
commands and a fresh prepared ledger. This is REQUESTED, not network authority.
A new exact review SHA with SESSION_OPEN/CONNECT_NETWORK/INVOKE_TOOL/
TERMINATE_AGENT grants is required before `execute`. The earlier JSON-only
approval cannot authorize these Wheel bytes. Proposed limits are two HTTPS
requests, 24,334,233 total bytes, 90seconds per request and300seconds per session;
redirects/retries/TLS bypass and response-driven requests remain forbidden.

Requests are reserved durably before dispatch. Downloads remain in a private
quarantine directory, including incomplete, malformed or policy-blocked files.
Existing filenames are never overwritten, and the exclusive execution claim
prevents restart from resetting the budget. A successful static audit does not
remove the requirement for installation/payload/native-mount review. This path
never installs, extracts native files, dlopens a library or executes an Agent.

The existing streaming RECORD verifier enforces512MiB expansion per Wheel,
member paths/types, exact publisher size/SHA and file-level RECORD hashes.
`audit_acquired_wheel` reuses WHEEL/METADATA identity/tag and content/startup
policy checks. The existing bounded OCI FileInspection parser records native
ELF architecture/DT_NEEDED/SONAME without executing the payload. Unknown static
ELF fields or content findings block static acceptance rather than creating an
exception. WAL/FULL Critical5second events, checkpoint, immutable receipt/ledger
and separate-process read-only audit/artifact restoration gate final completion.

The existing EnvironmentDependencyResolver receives audited root metadata and
preserves UNBOUND_CACHE for other candidate evidence. Satisfying a version
constraint does not prove installed ABI, source approval or a complete artifact
Lock. Keep exact additional installation quantity UNKNOWN until those bindings
are resolved. Local pytz/tzdata remain reuse candidates requiring new environment
approval; the existing Pydantic exception is not broadened by this acquisition.

## pandas test-content recovery

The original pandas2.2.2 Wheel remains quarantined: two URL user-info pattern
matches in one tests/io/formats/style/test_html.py member still fail whole-Wheel
content acceptance. The existing failure receipt/ledger and RECORD are immutable.
`prepare_pandas_runtime_payload` creates a separate inert ZIP projection, omitting
only pandas/tests/ and the original installed RECORD. Original METADATA, WHEEL,
license and retained file bytes remain unchanged. A separate original-RECORD.csv
is provenance; the new manifest describes the exact retained/excluded hashes.
This is not a Wheel, pip installation, content exception or runtime import proof.
The pandas test suite/test() helper is outside its supported runtime contract.

The existing scanner checks all retained policy-relevant files without an
exception. Static imports of pandas.tests from retained Python sources block
packaging. Dynamic/optional behavior and CP312 native loading still need a new
OCI probe and exact mounts; the64MiB AVI/runtime budget must be recalculated
before such a review. No native extension is extracted or executed by packaging.
The bound projection verifier rejects altered manifest/ZIP/provenance/member
bytes. A clean projection never changes the original Wheel's blocked verdict.

`vision_wheel_acquisition prepare --matplotlib-only` now produces a fresh exact
one-request/11,600,837-byte/300second scope. It cannot download pandas or resume
the old HALTED one-of-two session. The single-request scope retains the existing
archive/content/ELF/Audit/restore gates and never enables installation or OCI.

## Final static dependency bindings

`vision_bindings` binds five installed Wheel RECORDs and three Debian runtime
subsets to the verified virtual RootFS file hashes. Debian packages explicitly
use dpkg status/md5sums and SHA256 file inventories; a missing Wheel RECORD is
not fabricated. Existing local OpenCV, packaging, pytz and tzdata artifacts keep
original RECORD bytes, file hashes and source identities. Captured dpkg text is
encoded for the existing bytes parser, preventing the earlier AttributeError.
The completed image scan/captured evidence is reused on resume; `finalize` never
reads/decompresses the Archive again. No imports/native extraction/installation
or Docker invocation are performed by these bindings.

`DistributionMetadata(origin="BOUND_RUNTIME")` requires an artifact-binding
fingerprint and is accepted only by the existing resolver's static target path.
The managed executable/installer reconciliation rejects it. This permits
SATISFIABLE static constraints without relabeling installed files as official
Wheels or creating installation/ABI/reuse authority. The14 selected packages
comprise the12 previous gaps and the two pinned pandas/matplotlib roots. Debian
six is separate supporting OS evidence, not an invented Python Requires-Dist.

`vision-static-dependency-lock.json` and `standalone-execution-preparation.json`
bind exact artifacts and preserve pending runtime gates. Native parsing UNKNOWN
(including unsafe-search-path results from the existing parser) remains UNKNOWN;
it is neither a wrong-architecture verdict nor a successful dynamic-loader test.
contourpy/Pillow manylinux2.27/2.28 tags are checked against the pinned image's
glibc2.39 evidence. The verified static Lock does not certify the combined new
CP312 environment, Agent execution or Camera input. Existing Pydantic content
approvals and pandas/local payloads need exact new-environment reuse review.
`/work` noexec, the64MiB AVI cap and Managed policy remain unchanged. Native
staging/mounts, materialization/storage accounting and a fixed timeout must be
resolved before an executable review. Static Lock restoration is read-only and
never creates/resumes a live session or changes an old receipt/ledger.

## Integrated Standalone review (offline preparation)

`prepare_vision_integrated_review.py` verifies the pinned14-package static Lock,
original registration and existing Generated Harness with the existing Builder.
It seals exact local dependency bytes in a dedicated read-only runtime directory;
this is inert materialization, not a pip installation, import or Agent execution.
The pandas396-file projection retains the original Wheel's blocked verdict.
Pydantic's11 findings require an exact new-environment approval. Six local/root
Agent dependencies and five AAH support distributions need reviewed reuse;
eight other Agent dependencies remain in the pinned image. No whole host venv is
mounted. Existing sealed runtime trees may be reused only after full manifest,
hash, inode, ctime, mtime, owner, permission and inventory verification.

One review binds two explicit commands on the existing installer-config image:
`probe` and, only after successful Probe evidence, `agent`. Both use UID/GID65532,
read-only RootFS, network none, CPU2/RAM3GiB/PID128 and `/work` noexec. Only the
reviewed runtime directory permits native mapping. Kernel mountinfo and actual
read access must be verified inside the approved container. Existing image Config
remains unaccepted; `/usr/bin/python3` is the explicit entrypoint.

The proposed session lasts30minutes with at most3 Probe and3 Agent attempts,
one at a time; failed dispatches consume budget. Each container is limited to
180seconds; the original Agent process gets120seconds. The existing Balanced
watchdog and Critical5s/Operational15s/Finalizer30s Audit policy remain mandatory.
The existing AVI39,816,232bytes plus16MiB work/output tmpfs fits within64MiB.
Read-only runtime bytes are reported separately and never copied into `/work`.
Output is bounded to8MiB and transferred as hash-bound base64 records through
bounded stdout; no host write bind or docker cp is needed. Host restoration
rejects duplicate/escaping names and size/hash mismatches before writing.

The guest preserves intermediate command/exit/output/hash evidence, checks
strict original pandas/matplotlib pins, resolves18 static loader UNKNOWNs,
validates Schema and decodes the sealed120-frame fixture. The Agent mode repeats
these gates before calling unchanged `src/main.py` in baseline MOG2 mode with
EOF duration0. It reuses the existing Collector; zero events stay zero.
Synthetic AVI validation is not Camera E2E or physical sensor evidence.

The review's completion contract composes existing DockerCLI, process observer,
append-only session authority, PersistentAttemptAudit and SQLiteHarnessStateStore.
Activation must reserve before each dispatch, retain failed attempts and HALT
on OOM/resource/Audit/integrity/ownership/Cleanup failures. Ordinary implementation
repairs require cause, regression and revision evidence without changing protected
mounts/resources/payloads. Final acceptance joins actual process evidence, host
Collector, output hashes, resource limits, COMMIT, Drain, Checkpoint, Receipt/Ledger,
separate-process read-only restore and zero owned-resource residue. The offline
preparer creates neither a session Ledger nor execution authority. Managed paths
and all historic HALTED records remain unchanged.

`VisionStandaloneAuthority` adds only Vision phase reservation to the existing
SimulationDevelopmentAuthority chain/restore/complete implementation. It keeps
Probe3/Agent3 counters, pending dispatch and protective HALT across restarts.
Agent reservation requires a successful Probe receipt for the same code revision.
The four IntegrationApproval subjects bind the entire scope and exact review SHA;
REQUESTED, expired, missing, duplicate or cross-review grants cannot activate it.
The new policy has the exact existing Bridge-install image and30minute activation
window; it does not reinterpret the PX4 policy's fixed Base image or reserve API.

## Approved Standalone Live closure (2026-10-28)

The exact review `430ff650a5141a0e47b3bc71794734792a85ed7886958d1de2a5092890470693`
was executed with one fresh30minute session. The shared LinuxBuildHostSampler
initial relative-path error was fixed by passing an absolute existing output
directory. No BuildKit/image build/Export/Load was involved and disk checks stay
active. The dispatcher reuses DockerCLI, process observation, the existing Audit
Writer/durability barrier, Vision session authority, Collector and SQLite store.

Ordinary repairs retained every original Payload/support/Agent byte and Mount:
private OpenCV/Pillow library directories were supplied to the loader's search
context; an AAH-only verifier expression excludes the nested read-only AVI from
writable16MiB accounting; the Agent subprocess cwd was corrected from read-only
`/opt/agent` to the already approved `/work`. Exact baseline/revised support-code
hashes and the narrow in-memory verifier diff are recorded per attempt. The
original Agent is never patched. The new `reserve_cwd_recovery` adapter permits
only that one cwd diff, records distinct launch/qualified-ABI revisions and the
successful Probe receipt, and retains all original counters/expiry/protective
stops. Other code/dependency/mount/resource changes cannot use that path.

The approved budget consumed3 Probe and3 Agent attempts. All three attempts of
each type, including failures, remain in the append-only Ledger. A failed-attempt
receipt initially used HALTED too broadly; the actual session authority had no
HALT event, no pending dispatch or protection failure. That receipt is preserved;
subsequent normal-error attempts use FAILED_RETRYABLE and never reactivate a
HALTED authority. The first result-checkpoint event used an invalid SessionEvent
literal and was repaired with the existing TOOL_RESULT contract; its original
receipt/Audit were preserved and independently restored before retry.

The final real baseline MOG2 run completed120 produced/processed frames with no
pending frames, drops, events or clips. Six per-run output files/51,440bytes were
validated; empty events and clips are the actual result of the fixed synthetic
AVI. Combined runtime/process/output/durability/cleanup evidence supports the
Standalone verdict. Collector's intentionally narrower schema-only flags remain
unchanged. Result JSON, metrics, raw file hashes and Agent/Harness/Run identifiers
are persisted in SQLite and independently restored. The authority is COMPLETED;
all6 owned container cgroups are empty or removed. Lifetime terminal CPU and RAM
peak remain UNKNOWN where only sampled cgroup counters were observed. This does
not verify camera traffic, sensor DATA_FIT, real-drone performance or Agent quality.
