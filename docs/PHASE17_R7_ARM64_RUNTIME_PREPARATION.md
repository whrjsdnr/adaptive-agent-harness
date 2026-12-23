# Phase17-R7 ARM64 dependency and emulation preparation

R7 extends PortingManager, EnvironmentDependencyResolver and the existing
HarnessSpecificationGenerator hardware plan. No Agent, native dependency,
execution framework or scheduler is recreated. Existing R6C acquisition evidence
is restored read-only; old COMPLETE/HALTED sessions are never resumed.

The input is eight whole ARM64 Wheels and the exact 396-file pandas projection,
with all nine original Wheel hashes retained. The original pandas content verdict
remains BLOCKED. OpenCV/Pillow static RPATH approvals retain their exact ELF,
hash, virtual-directory and environment scope; they authorize no dynamic loader.

`prepare_arm64_runtime.py OUTPUT` runs offline. It requires a new artifact output,
verifies the pinned R6C report index/receipt/Audit and original artifact hashes,
and checks the prior static source lock. It reuses five universal Wheels and the
source bindings for cycler, pyparsing, python-dateutil, pytz, tzdata and six.
Local RECORD subsets are read-only and never imported or mounted as a venv.
Virtual OCI inventory rechecks are historical source evidence, explicitly not
newly extracted target bytes. Wheel digest and file-inventory manifest digest
are different fields. Supplier provenance gaps remain explicit.

The Pydantic scanner is unchanged. Its eleven matches in networks.py are stored
as rule/line/match hashes plus member/Wheel hashes, with no secret values and no
approval inheritance. A final content exception requires a concrete ARM64
environment and purpose. Unknown Requires-Python is not assumed compatible.

The typed preparation lock contains exact versions, artifact/source hashes,
metadata and dependencies, native ELF evidence, RPATH scope, source inventories,
content state and a separate required runtime reuse approval. The existing
resolver receives verified universal Wheel evidence as well as native Wheels.
The pandas projection is not fabricated as an installable whole Wheel. Debian
Depends evidence (including dateutil -> six/tzdata) remains in source provenance;
it is not invented as upstream Wheel Requires-Dist.

Native SONAME catalog candidates are distinguished from actual search-path
resolution. External libraries and ambiguous providers are reported. manylinux
tag floors are declarations, not target GLIBC/GLIBCXX symbol or NumPy ABI proof.
No QEMU, foreign Python, dlopen, native extraction or Docker command runs.

QEMU PATH/file identity and binfmt files are observed only. Generic binfmt
support is not ARM registration. Host Python/loader/GLIBC are never substituted
for ARM64 evidence. No local ARM64 Base digest is invented from an image tag or
a historical x86 image. Docker daemon inventory is not queried in preparation.

While Base/loader, source payload materialization, content/reuse, Mount and native
ABI bindings are missing, `arm64-dependency-lock.pending.json` is
BLOCKED_NOT_INSTALLABLE. The Harness manifest is a Generator plan, not a runnable
container. Deployment/rollback retain unknown target/device digests and preserve
the original Agent/x86 runtime. Resource profiles are RESOURCE_SIMULATION.

`review-pending/execution-approval-request.json` consolidates hashes, proposed
resources/workflow, gates, Audit and Cleanup. It is deliberately
BLOCKED_MISSING_EXECUTION_BINDINGS_NOT_REQUESTED: no grants, commands, session,
expiry or fabricated image/Mount binding. Its digest is a preparation integrity
hash and cannot authorize Live work. A runnable exact-SHA review requires actual
emulator, Base/loader, complete target content/payload and Mount identities first.
Downloads, installations, Docker/QEMU/image creation remain separately approved.

R7 tests cover acquisition tamper, target ABI, projection identity, source file
binding, content/unknown state, catalog ambiguity, binfmt and immutable runtime
authority. Final Lock/Harness/emulation/device VERIFIED is withheld without
evidence. Phase6A stays BLOCKED/INCONCLUSIVE and optimization stays HOLD.
