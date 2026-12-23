# Phase17-R13 — ARM64 closure and acceptance preparation

The overnight request permits autonomous offline work and expresses project-only
intent. It explicitly retains exact-SHA and fresh-session gates for network,
installation, Docker and QEMU. It does not activate the proposed ten-hour budget.
Existing COMPLETE/HALTED sessions, artifacts, images and original Agent stay intact.

## Next executable boundary

`scripts.arm64_system_metadata` is an adapter over the existing
`vision_dependency_metadata` session, PersistentAttemptAudit, independent restore,
Linux host sampler and `arm64_foundation_acquisition.https` transport. It does not
create another runtime framework. Preparation produces REQUESTED_NOT_AUTHORIZED;
execution requires four external IntegrationApproval grants bound to exact review
SHA, scope hash and expiry. No approval is synthesized from this document.

The request is only Debian trixie ARM64 InRelease and Packages.xz: two sequential
HTTPS GETs, 600 seconds, 33MiB response maximum, zero redirects/retries. The Base
pinned archive keyring supports multiple Debian signatures while the exact trixie
automatic fingerprint remains mandatory. It authenticates InRelease before the second request's
same-repository by-hash URL is derived. Both compressed and decoded index hashes
and sizes must match signed metadata; XZ memory is capped at128MiB, expansion at
256MiB. Missing signed Valid-Until remains UNKNOWN; metadata acquisition never
approves freshness for installation or Runtime. No DEB or content exception is
included in this review.

The metadata-specific conservative protection stops above10% full PSI, below3GiB
MemAvailable, above256MiB Swap growth, OOM increase/unknown OOM observation, or
below1GiB free disk. It samples before requests and between64KiB response reads;
this is not continuous monitoring during signature/parsing. Network reads use the
existing five-second socket timeout. Managed and old session policies are unchanged.
Failed requests count. Raw response prefixes, commands or exception records,
resource samples, Ledger, Receipt, Audit/Drain/Checkpoint and separate-process
restore are retained. A HALTED result with intact Audit is not an Audit failure or
permission to retry. A fresh session is mandatory.

Eight missing SONAMEs still have seven package-name hints, not seven confirmed
DEBs. The Debian ARM64 versions, archive hashes and transitive set must be solved
from authenticated target metadata, then actual DEBs must pass static inspection.
Ubuntu amd64 metadata cannot supply this evidence. DEB acquisition and subsequent
ABI/MOG2 runs need their own fully pinned review after that information exists.

## Acceptance package

`scripts.prepare_final_acceptance` freezes historical report hashes and the R12
preservation index, with a read-only verification mode. It emits an evidence matrix,
October30 acceptance procedure and November2 hardware/Agent intake template.
No current Docker/target capability, runtime success, or minimum hardware is inferred
from a report hash. Historical x86 MOG2/Camera/Benchmark/Stop results are retained;
required compatibility UNKNOWN is not PASS and optimization remains HOLD.

October30 checks proceed through source preservation, Hardware Profile, requirement
analysis, six fit dimensions, Harness generation, historical Standalone and Camera
paths, active Stop/partial-result handling, ABBA/Bootstrap, porting status, and
independent durability/Cleanup. Re-execution is required only for changed contracts
or a specifically authorized acceptance run. A newly authorized run still requires
current image/source/mount/resource/ownership preflight and append-only records.

November2 intake requires actual device architecture, OS/kernel, CPU/RAM/storage,
container/GPU/NPU drivers, power, camera calibration/resolution/FPS/clock/topics/QoS,
Agent source/license/hash/dependencies/CLI/input/output/minimum-resource contracts.
Absent device properties remain UNKNOWN. RESOURCE_SIMULATION or QEMU does not prove
real-device performance, ROS compatibility, flight readiness or deployment authority.

Final acceptance remains pending execution and user acceptance criteria.
Phase6A BLOCKED/INCONCLUSIVE and OPTIMIZATION_VERIFIED HOLD remain unchanged.
