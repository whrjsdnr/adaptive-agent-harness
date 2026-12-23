# Phase 16 — Edge Agent Incubation & Porting Integration

Sensor requirements and hardware data provision now use the existing Compatibility
Engine and sensor port described in [Phase16-D](PHASE16D_DATA_COMPATIBILITY.md).
Offline transform support does not complete the native video/ROS runtime bridge.

## Current focus (2026-10-27)

AAH adapts a Harness to an existing drone/robot Agent and target hardware. It does
not create Agents, perception models, maps or flight controllers. Reuse the
Phase13 telemetry Runtime, Phase14 Fixture/Benchmark and Phase15 Standalone
Harness evidence within their recorded scopes; do not rerun them as a prerequisite.

Research Agent work is stopped and retained as a general Python Agent experiment.
Its HALTED Ledgers, Receipts, Audit databases, partial files and uncommitted code
are preserved. Shared generic functions include source hashing, locked dependency
inventory, COPY-only packaging, resource observation and durable Audit/SQLite;
this does not transfer Research execution grants to an Edge Agent.

The local `team_project/team_project` is a real CPU OpenCV MOG2 motion/zone monitor,
not a learned object detector or a ROS2-native Agent. Its native `src/main.py`
supports local video paths, headless processing, zone JSON and CSV/result files.
No external model or API is needed for that declared local-input mode. Python3.10
and four pinned package versions are documented; installed OCI/ABI and minimum
CPU/RAM remain unverified. A moving drone-camera task is not established by the
fixed-camera zone-monitoring implementation. The source and supplied zones stay
read-only. A missing input video is not replaced with fake Agent results.

Existing onboarding now accepts `--input-transport FILE_CLI`, `--output-transport
FILES`, `--workdir /work` and repeated `--resource-file config.json`. These flags
are shared by CLI and TUI, require no manual Manifest editing, and preserve legacy
serialization when transport/workdir is omitted. Supplemental resources are hashed
and copied into the package with existing no-follow/Hardlink/private-tree checks.
The native Agent file itself is not patched. Resource limits and writable runtime
directories remain planned until actual kernel/Runner evidence exists.

Repositories with large generated output trees can explicitly select scope with
`--exclude-source-dir outputs --exclude-source-dir results`. This is per-registration,
not a global ignore-rule expansion. The Analyzer records those directory names in
AgentSource; onboarding, packaging and later source checks reuse the same scope.
Links in the omitted trees are not followed. Excluded code/resources cannot be
reintroduced as entrypoints or supplemental files. The original project root and
selected-file hashes remain the provenance; omitted assets/completeness stay UNKNOWN.
Earlier inventory-limit failure Receipts are retained when a corrected static
registration is submitted. No source tree is deleted or modified to pass inventory.

FILE_CLI, JSONL_STDIN and ROS2_READ_ONLY are separate input contracts; FILES,
JSONL_STDOUT and JSON_DOCUMENT_STDOUT are separate outputs. Declaring PX4 Topic names
does not make a video CLI consume ROS2/JSONL, or a CSV file become JSONL stdout.
Simulation preparation and `/simulation` fail closed with
SIMULATION_IO_TRANSPORT_ADAPTER_REQUIRED for those unsupported transports. No
telemetry-to-image or fabricated task conversion is inferred. Video acquisition,
pixel encoding/timestamps, EOF/backpressure and a file-result collector need real
contracts before this candidate can run with the existing telemetry-only pipeline.

Use the existing workflow:

```bash
./aah onboarding init --project "$PWD" --output "$PWD/artifacts/MY_EDGE_PROJECT" --objective "Read-only sensor processing"
./aah onboarding --state artifacts/MY_EDGE_PROJECT/state.sqlite agent register --help
./aah chat --incubation-state artifacts/MY_EDGE_PROJECT/state.sqlite
```

Register the actual Agent, then hardware, generate the Harness, select a supplied
map, inspect simulation readiness, optionally benchmark/adapt, and prepare Porting.
The CPU vision candidate can be statically registered without inventing ROS Topics.
When no physical target is supplied, use an explicitly RESOURCE_SIMULATION profile;
do not label host-derived caps as device observations. Core minimums stay UNKNOWN.

`maps/` inspection never creates/edits maps. If absent, the verified default-world
evidence remains available as a prior Fixture result, not a new user-map success.
No Edge Live runs are authorized by old Research, Fixture or completed sessions.
Prepare a usable, source/input/image/resource-bound session only after the Agent's
input semantics and environment are ready. No optimization measurements are invented;
existing ABBA/Bootstrap HOLD is retained when improvement was not demonstrated.

## Prepared local Edge workspace

The inspected source is registered in
`artifacts/phase16-edge-incubation-20261027-3f2408bd/edge-project/agent-manifest.json`.
The same directory contains `hardware-profile.json`, `runtime-contract.json`,
`porting-manifest.json`, generated package files and immutable preparation Receipts.
Open its persisted workflow without manually editing JSON:

```bash
./aah chat --incubation-state artifacts/phase16-edge-incubation-20261027-3f2408bd/edge-project/state.sqlite
```

Use `/agent`, `/hardware`, `/harness`, `/maps`, `/simulation`, `/benchmark`,
`/adaptation`, `/porting-status`, `/history` and `/project` to inspect the checkpoint.
`/agent register --help` and `/hardware register --help` expose the existing typed
registration commands. The reproducible registration arguments are recorded in
`final-cli-registration-command.json` alongside the workspace; they do not run
Agent code. The standalone entrypoint is proposed, not executed.

Current blockers: no supplied input video, no verified ROS2 image-to-video/file-result
adapter, unknown OCI dependency/ABI readiness and no physical target profile.
Do not invoke the generated native CLI until input mounts, writable output, runtime
readiness and the exact DEV_TEST execution contract have been reviewed. A synthetic
2-core/3-GiB profile is a planning aid, not proof that these limits were enforced.
The existing Fixture regression route remains available; it is not a new real
vision-Agent, user-map or hardware Live result.

## Preserved historical Research registration notes

Use the existing onboarding/Compatibility/Generator/Builder/Porting/SQLite/TUI
composition. Registration of real source is distinct from execution of that
source, simulation compatibility, and physical device readiness. Phase 6A remains
BLOCKED / INCONCLUSIVE.

## Local candidate evidence

The October 23 inspection found existing Research, coding and SOC Agent projects.
The Research Agent at `<workspace>/Agent` is registered with USER origin;
it is not an AAH Fixture or a newly generated Agent. Its installed `research`
console entrypoint accepts a research question and emits ResearchSearchResult JSON.
The selected proposed mode explicitly uses mock search. That mode is not real
literature retrieval, LLM inference or robotics perception. No Agent is imported
or executed during analysis, registration, packaging or queries.

Analyzer and registration inventory share exclusions for development caches,
environments, build output and management directories, including `.uv-cache`.
Links inside those excluded trees are never followed, hashed or copied. Links and
special files in actual source still fail closed. Excluded paths cannot become
supplemental entrypoints. Existing `uv.lock`, when present, is hashed, copied and
rechecked before generation/export. This binds lock bytes; it does not prove
dependency installation, wheel architecture support or source completeness.

The source remains read-only. Manifest provenance references the original project,
not a fabricated Agent snapshot. AgentAnalyzer's analyzed-file closure remains
explicit; omitted dynamic resources and completeness remain UNKNOWN.

## Readiness boundaries

No target edge device was supplied. The existing
`TargetProfile.simulate_resources` produces RESOURCE_SIMULATION using local host
observations and proposed CPU2/RAM3GiB caps. These are configuration caps, not
enforced limits or a claim about a real edge board. Unknown minimum requirements
keep Core UNKNOWN. Do not replace missing requirements with invented measurements.

The immutable Phase13–15 Runtime is preserved. Its prior Fixture success does not
attest that the Research Agent's LangGraph/Textual/etc. dependencies or installed
console script exist in that image. PREINSTALLED_DEPENDENCIES_UNKNOWN blocks execution.
No installation, image creation, external request or package download is performed.

The current simulator publishes four typed PX4 ROS2 telemetry topics. The selected
Agent consumes a question string, not those messages. A structural JSON envelope
does not supply task semantics. Do not manufacture a security incident, research
question or replacement robotics Agent from telemetry merely to pass E2E.
`/simulation` reports the missing Topic contract and semantic adapter explicitly.
An adapter needs a user-defined task/input mapping or an actual compatible Agent.

Phase15's completed 1/1 session remains closed. Real Agent execution needs a fresh
project/source/command/image/resource-bound session after its input and environment
contracts are ready. Do not request approval for an unusable command or reuse the
Fixture's exhausted grants. Offline changes and tests do not create execution authority.

## Existing user interface and artifacts

The prepared real-source workspace is beneath
`artifacts/phase16-real-agent-20261023/research-agent-project/`.
Open it with the existing interface:

```bash
./aah chat --incubation-state artifacts/phase16-real-agent-20261023/research-agent-project/state.sqlite
./aah onboarding --state artifacts/phase16-real-agent-20261023/research-agent-project/state.sqlite show --command /simulation
```

Existing commands show Agent, synthetic target, generated Harness, map absence,
simulation blockers, optional Benchmark, non-adopted Adaptation, static Porting
and Receipt/Audit history. Queries do not start an Agent or create an Authority.
Porting manifests retain environment readiness/blockers and Core verdict alongside
architecture, dependencies, Health/Shutdown and rollback metadata. UNKNOWN remains
visible; neither amd64 preparation nor ARM64 manifest metadata proves device execution.

## Acceptance

- Real-source registration and exact package bytes may be verified statically.
- HARNESS_BINDING_VERIFIED must state whether it covers static package binding or
  actual running execution. The current real Agent has static binding only.
- REAL_AGENT_SIMULATION_E2E_VERIFIED requires real compatible input, actual Agent
  execution, Schema results, resource enforcement, Audit/SQLite restore and cleanup.
- EDGE_PORTING_READINESS_VERIFIED requires dependency/ABI/architecture evidence;
  physical ARM64, sensors, drivers, GPU/NPU, thermal and power remain separately UNKNOWN.
- Benchmark is optional. No baseline or measured improvement means no optimization
  adoption; keep HOLD instead of generating synthetic performance numbers.

The final report references candidate inspection, source/lock hashes, actual
prepared artifacts, tests, prior Runtime evidence, live count and remaining inputs.

The [R1 standalone contract](PHASE16_R1_RESEARCH_STANDALONE.md) removes simulation
from Research Agent execution, checks local conditional runtime dependencies and
corrects the output domain projection in new artifacts while preserving old records.
