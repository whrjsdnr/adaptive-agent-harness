# Phase 15 — User Agent onboarding and edge preparation

AAH generates a Harness for existing code; it does not generate or patch the Agent.
Phase 6A remains BLOCKED / INCONCLUSIVE.

## Reuse and evidence

`aah onboarding` and `aah chat --incubation-state` share one dispatcher. The new
`orchestration.user_incubation` composes AgentAnalyzer, CompatibilityEngine,
PortingManager.onboard_agent, Harness Generator/Builder, map inspection, simulation
preparation and the existing SQLite store. USER_INCUBATION_V1 uses its exclusive
writer, read-only restore, commit checks and append-only local Audit. No Agent
import, installation, external API or provider is dispatched during preparation.
Only the explicit approved `simulation run` action dispatches Docker.

Python, ROS 2 and container project directories can be registered. An unpacked
package directory is accepted; archive extraction and remote image fetching are
not implemented. Registration hashes the entrypoint/analyzer closure and existing
package.xml/Dockerfile. XML entities/DOCTYPE are forbidden. ROS dependencies are
metadata, not proof of installation. Arbitrary container executable closure/ABI is
UNKNOWN. Source and supplemental files are rechecked before generation/export.

Agent contracts collect entrypoint/argv, Python/ROS requirements, dependencies,
schemas/topics, CPU/RAM minima, GPU/NPU/network and Health/Shutdown. Missing facts
remain UNKNOWN. Hardware registration keeps user-declared CPU architecture/cores,
RAM/Swap, OS/Kernel, GPU/NPU, sensors, drivers/ROS, network/storage separate from
actual observations. actual_device_verified is false. The measured local host is
never substituted for the target. Core FIT is static, not a device benchmark.

Generated settings are bounded to CPU <=2, RAM <=3GiB, PID128, network none,
non-root 65532, no privilege escalation and requested read-only root. Existing
Builder copies/verifies an explicit allowlist without editing source. Dependencies
select unverified PREINSTALLED metadata; no installer runs. runtime-contract.json
records IO, Health/Shutdown, logging and existing Runner cleanup bindings. A Health
probe and actual resource enforcement are not claimed to have occurred.

## Workflow without editing JSON

Use the actual Git repository and a fresh private directory beneath artifacts/.
Register new inputs in a new workspace instead of rewriting prior bindings.

```bash
./aah onboarding init --project "$PWD" \
  --output "$PWD/artifacts/my-agent-project" --objective 'Evaluate navigation Agent'
./aah onboarding --state "$PWD/artifacts/my-agent-project/state.sqlite" agent register \
  --source /absolute/existing-agent --kind PYTHON --entrypoint app.py \
  --argv 'python /opt/agent/app.py' --image 'repository@sha256:EXACT_64_HEX_DIGEST' \
  --os Linux --architecture x86_64 --min-cores 1 --min-ram-mib 256 \
  --gpu no --cuda no --network no --python-version 3.12.3 \
  --input-field observation:object --output-field result:object \
  --health 'One result per input' --shutdown 'SIGTERM then drain' --source-complete
./aah chat --incubation-state "$PWD/artifacts/my-agent-project/state.sqlite"
```

Replace the placeholder with a real pinned image reference. Inside the TUI:

```text
/hardware register --name edge --architecture x86_64 --cores 4 --ram-gib 8 --swap-gib 0 --storage-gib 32 --os Linux --kernel 6.8 --python-version 3.12.3 --docker yes --gpu no --cuda no --ros jazzy --network isolated
/harness generate --cpu 2 --ram-mib 2048
/maps list
/maps select --world user-world.sdf --runtime-state /absolute/qualified/state.sqlite
/simulation prepare --runtime-state /absolute/qualified/state.sqlite
/porting-status prepare
/history
```

Map selection is optional and never creates/edits maps. User maps must already
exist under project maps/. Default fallback is marked VERIFIED_DEFAULT, never USER.
Existing validators check SDF, resource paths/hashes, plugin compatibility and
sensors. Runtime capabilities, image acceptance receipt and inventory come from
the operator-selected qualified simulation checkpoint, not a hard-coded timestamp.

ROS agents supply repeated `--topic TOPIC=PACKAGE/msg/TYPE` and `--ros jazzy` flags.
Schema flags accept `--input-nullable NAME`, `--output-nullable NAME`,
`--input-optional NAME`, `--output-optional NAME`, `--allow-extra-input` and
`--allow-extra-output`; modifiers require a declared field.
Only the existing read-only PX4 topics can enter SimulationAgentContract. User
executors, custom dependencies, JSONL adapters and user-map runtime mounts remain
blocked at the existing review boundary. Registration does not grant execution.
The legacy fixture simulator supervisor Harness differs from the standalone generated
Harness; its same_harness_executed=false evidence remains unchanged. For the qualified
ROS 2 Fixture, `harness generate --cpu 2 --ram-mib 3072 --runtime-state CHECKPOINT`
instead generates a simulation-aware standalone package. Its exact generated
specification is the actual reviewed container command. A Harness launcher executes
the packaged original Agent without modifying its source, measures child CPU and
lifetime RSS separately, and checks exit/timeout/reaping. Four read-only binds provide
the Harness, original packaged Agent, package manifest and qualified executable gz
helper. The accepted Runtime image is reused without rebuilding it. CPU2/RAM3GiB/
swap0/PID128 and affinity are shared by the complete simulation Harness; they are not
separate Agent cgroup limits. Enforcement is verified only from actual runtime evidence.

Queries: /project /agent /hardware /harness /maps /simulation /benchmark /adaptation
/porting-status /history. Preparation actions create files. The explicit
`/simulation run --review-sha256 SHA --approvals FILE` action requires three typed
fresh approvals for the newly generated review; it never creates approvals.
/help and per-action --help describe flags. Querying a missing DB does
not create/repair it. Views keep current_liveness UNKNOWN.

## Optional Benchmark, approvals and porting

SimulationIncubationRequest.benchmark_requested=false permits one functional trial
without weakening the comparison policy's >=3 repetitions. Default true is omitted
from historical wire payloads. The adaptation evaluator rejects a non-Benchmark
request. Later comparison needs a new plan/session. Phase14-R1's inconclusive
RAM-only result and completed 23-container Ledger remain historical and unchanged.

Simulation preparation emits a new exact review bound to implementation, input,
image, commands, resources, time/count budget and three-action approvals. It does
not issue APPROVED grants or create active Authority. Completed/expired Phase13/14
sessions do not authorize Phase15. Actual execution uses the existing DEV_TEST
resource/Audit/cleanup gates only after a fresh exact approval. Arming, Offboard,
motor and actual hardware control remain prohibited.

The standalone review allows one run, a 900-second cumulative session and a
150-second container within the existing Balanced watchdog and cleanup gates.
Its durable Authority reserves before dispatch; any failure halts this session.
Existing Authority/policy files prevent activation again, including after restart.
Queue Drain, child reaping, container removal, Audit and Receipt acceptance remain
mandatory. Queries verify historical Ledger/Receipt bindings and never auto-resume.
The old Phase15 review does not authorize this changed package/command/mount scope.

The generated package (Dockerfile, Compose, source, dependency metadata/checksums),
portable-harness.json and porting-manifest.json form static porting preparation.
The manifest includes target architecture/runtime, dependencies, ROS/sensors/drivers,
Health/Shutdown, resource policy and a destination rollback procedure. No image is
built; no rollback is executed. amd64 and ARM64 remain distinct. ARM64 build/device
execution, drivers, GPU/NPU, power and thermal verification remain UNKNOWN/NOT_TESTED.
Paths, dependencies, image and execution approvals must be revalidated on destination.

Receipts are atomically published before SQLite commit. Receipt/commit failure can
leave an orphan STATIC_PREPARATION_ONLY artifact; it is preserved and is not a
successful registration. Failed writes stop the action, preserve safe first-error
codes and Audit references, and never trigger overwrite/reset/automatic recovery.
Local SHA-chain verification is not SOC authentication or current process evidence.

Report onboarding, hardware schema, static generation/binding, map inspection,
actual user simulation, adaptation, porting and TUI independently. Fixture/default
contract tests cannot earn user Agent/map/device Live VERIFIED markers.
