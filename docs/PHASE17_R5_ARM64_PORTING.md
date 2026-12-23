# Phase17-R5 ARM64 closure and emulation preparation

The verified x86 MOG2 Agent, its source bytes and successful R1/R4 evidence are
retained. R5 is offline preparation, not permission to fetch, install, build,
register binfmt or execute an emulator/Agent. Existing COMPLETE/HALTED sessions
cannot be resumed. Phase6A remains BLOCKED/INCONCLUSIVE; optimization remains HOLD.

## Target and closure

Generic Linux aarch64/CPython3.12 CPU-only resources are a RESOURCE_SIMULATION
profile. Physical device, clock, power, GLIBC/GLIBCXX, sensor inventory and ROS2
Jazzy ARM image are UNKNOWN. The eight pinned x86 native packages require target
replacements; pydantic-core is an additional native support prerequisite. Source
hashes are never recorded as ARM artifact hashes. Pure Python tags are checked
against Python3.12 but still require exact-byte content and environment reuse
review. No x86 native extension is mounted as an ARM extension.

PortingManager composes the existing HarnessSpecificationGenerator hardware plan
and source artifact audit. Existing EnvironmentDependencyResolver is evaluated
with explicit aarch64 markers and source-version constraints. This projection
does not turn x86 METADATA into ARM Wheel-bound evidence. The pending lock is
BLOCKED while target metadata, complete transitive artifacts or ABI remain
unknown. No executable Container specification is emitted without a pinned
ARM64 image and resolved dependency closure. Deployment and rollback plans keep
their unknown device/image identities rather than inventing a working target.

## First acquisition boundary

The existing vision_dependency_metadata controller has a separate exact ARM64
metadata-only operation, preserving the original two-document x86 contract.
Nine official version JSON requests cover the eight native packages plus
pydantic-core. Exact versions/URLs, curl hash, implementation and input hashes,
expiry, request reservation, Audit and independent restore are review-bound.
This is a ten-minute metadata session, not an eight-hour emulation approval.

No Wheel URL or hash is guessed before publisher metadata. The parser records all
eligible aarch64 manylinux CP312 or compatible abi3 candidates; a universal
Python3 Wheel may also be a candidate. It rejects wrong architecture/interpreter,
yanked releases, mirrors, unbounded sizes, malformed digests, duplicate names and
direct dependency URLs. Empty platform sets must not default to the analyzer's
host. Target GLIBC remains UNKNOWN even for a syntactically valid manylinux tag.
Missing Requires-Python/Requires-Dist is explicit and blocks closure.

After approved metadata acquisition, actual Wheel filenames/size/SHA/URLs permit
a separate exact-byte download review. RECORD, path/link/size, content policy,
ELF183, SONAME/DT_NEEDED, GLIBC/GLIBCXX, NumPy ABI and all transitive dependencies
must pass before target Lock acceptance. Old Pydantic exceptions do not transfer.

## Runtime gates

QEMU PATH and binfmt files are observed read-only. No registry/Docker query,
emulator invocation, module loading or binfmt registration happens in preparation.
No pinned ARM image/loader exists currently, so Docker/QEMU execution is blocked.

A later approved emulated session may propose concurrency1, CPU2/RAM3GiB/PID128,
network none, up to5 ABI probes and5 Agent trials. It must bind actual emulator,
ARM image/Python/loader, mounts/UID/noexec and payload before activation. Sequence:
native imports, strict Agent versions, schema/FFmpeg/AVI, unchanged MOG2 entrypoint,
Collector/SQLite separate restore, Audit drain/checkpoint and cleanup. OOM,
resource pressure, Audit/cleanup/ownership/integrity failure HALTs the session.
Emulation is never a real ARM device performance or sensor compatibility result.

`prepare_arm64_porting.py` prepares one blocked runtime/lock plan and one exact
metadata acquisition review. It grants nothing and performs no network/Live work.
