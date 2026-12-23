# Phase 17 — Hardware adaptation and Edge preparation

Phase 17 composes existing AgentAnalyzer, CompatibilityEngine, Generator,
PortingManager, CandidatePlanner, Phase 11/14 ABBA, HostHarnessManager and the
IncubationProject SQLite/Audit path. Preparation performs no import of Agent
code, package installation, image build, Docker command or hardware access.
Phase 16 Camera E2E remains historical evidence for its exact source, image,
input and execution contract; it is not transferred to another architecture.

## Hardware and requirements

HardwareRegistration retains TargetProfile, architecture, OS/ABI, CPU count,
RAM/storage, GPU, Python/runtime/deployment, kernel, swap, NPU, sensors/drivers,
ROS and network. Optional CPU frequency in Hz, container runtime, DDS and power
budget in watts extend this same registration. Missing quantities remain null.
Negative quantities are rejected. Existing registrations serialize as before
when these optional fields are absent.

This registration has no real-device attestation. Phase 17 plans therefore say
RESOURCE_SIMULATION, retaining the original declared capacities and their Fact
provenance. A separate target snapshot uses explicit simulated limits when CPU
and RAM are known; no original registration or physical HostProfile is rewritten.
An ARM64 declaration does not turn the x86 host into ARM64 hardware.

The Agent Requirement Manifest contains the existing source-bound analysis,
explicit operational facts, direct dependencies, resolved Artifact references
when available, sensor contracts, transports, schemas and entrypoint. Unknown
native-library closure, storage minimum and transitive dependencies stay null or
UNKNOWN. Static imports never manufacture CPU/RAM sufficiency or input semantics.

## Preparation and generation

Use the existing onboarding dispatcher or terminal UI:

```bash
aah onboarding --state /absolute/project/state.sqlite adaptation prepare
aah adaptation inspect --state /absolute/project/state.sqlite
# Terminal UI: /adaptation prepare, /adaptation inspect, /adaptation
```

Optional `--input` accepts EdgePreparationRequest with an exact target
CompatibilityTarget, hash-pinned local lock/Wheel paths and an optional kernel
requirement. Existing inspect_wheel and EnvironmentDependencyResolver verify
local bytes, RECORD/content policy and locked version/tag closure. No downloader
or installer is called. Python/OS/architecture must match the registered target.
A prior content approval never blanket-authorizes a new environment.

`adaptation prepare --generate-harness --cpu 2 --ram-mib 1024` composes the
existing generator/package builder after preparation. It copies a static review
package only; it does not build an OCI image or run the Agent. UNKNOWN produces
review-only output, never PASS or execution authority. The separate existing
`harness generate` entrypoint checks any bound Phase 17 plan too. Required
incompatible input or an incompatible platform blocks generation. A kernel
change or VM requirement is reported as VM_REQUIRED_PLAN_ONLY; VM execution is
not implemented. Runtime-specific standalone generation remains a separate
existing contract.

Six dimensions stay independent: CORE_FIT, DATA_FIT, ABI_FIT, RESOURCE_FIT,
RUNTIME_FIT and PORTABILITY_FIT. FIT is a static contract result in this plan,
not an execution verdict. All must be FIT for STATIC_READY; otherwise UNKNOWN
is preserved. Native loading requires later target-runtime evidence. Resource
sufficiency also requires storage/power and measured data, so CPU/RAM declarations
alone do not produce complete RESOURCE_FIT. NPU/ROS declarations are compared
when required; DDS communication remains a separate runtime test. Existing
sensor kinds/transform implementations are reused; new LiDAR decoding is not
implemented by this phase.

## Benchmark, adaptation and ARM64

CandidatePlanner.plan_static_adaptation produces evidence-bound environment and
data review steps. It neither patches the Agent nor invents worker/buffer values
from the Agent's type. With no measured baseline there is no verified optimum,
automatic adoption or executable optimization candidate.

The plan reuses benchmark.paired.schedule: two warmups plus five ABBA blocks,
22 replay operations minimum. Phase 14's concrete capture/replay contract has
its own fixed image, fixture and budget. It must not be relabelled a generic
MOG2 Benchmark. A proposed 20-Live budget cannot cover those 22 separate replay
operations (capture adds another operation if needed). This is an explicit budget
blocker; warmups are not omitted. Metrics remain null until measured. Existing
block_bootstrap/analyze_simulation_trial/ExperimentEvaluator preserve their
input, policy, equivalence, missing CPU/peak-memory and statistical gates.

ARM64 preparation retains exact target architecture and dependency context,
static compatibility, image/deployment and rollback plans. No ARM64 image,
QEMU run, real-device validation or rollback is claimed. Wrong-architecture
Wheels and unknown GLIBC/libstdc++/sensor evidence block readiness. The original
image/source references are retained; no tags or installed layers are changed.

## Queue and persistence

HostHarnessManager defaults remain FIFO and reject nonzero priority.
`allow_priority=True` enables explicit integers 0..9 for a newly configured local
manager, higher first, stable FIFO among ties. No preemption or reservation
replacement occurs; capacity, UNKNOWN availability, cancellation, stop and
termination checks are unchanged. Checkpoint capture/restore validates and
preserves the policy and queue order. Default-zero fields are excluded from
serialized legacy requests/checkpoints to preserve historical fingerprints.
Priority is an operator configuration, not a learned scheduler or permission.

Preparation reuses _mutate/_artifact, private immutable JSON, SessionAudit and
SQLiteHarnessStateStore checkpoints. `load_adaptation_plan` revalidates the
current source, target/sensor input fingerprint and pinned dependency bytes.
TUI/CLI inspection never resumes a Runner. A separate process can restore the
same checkpoint and Artifact chain read-only. Old Receipts/Audits/Ledgers are
never edited or reactivated.

## Execution boundary and acceptance

The proposed 8h/20 Live/10 Benchmark/10 Adaptation budget is not execution
approval. A valid exact review must bind concrete source/image/input/commands,
resource/network/Mount/content policies, expiration and a fresh authority. Missing
inputs or the ABBA budget conflict yield a non-executable readiness report,
not an approval request that could authorize arbitrary commands. Ordinary
in-scope implementation recovery is allowed after exact approval; protection
failures still HALT and cannot reset cumulative budgets.

Schema/unit/static generation/queue bookkeeping acceptance is separate from
real Benchmark/adaptation, ARM runtime and device performance. No Phase 17 Live
is authorized by preparing or inspecting a plan. Phase 6A BLOCKED / INCONCLUSIVE
and Managed policies remain unchanged.
