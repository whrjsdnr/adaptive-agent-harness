# Phase 21 — Harness adaptation campaigns

AAH generates specifications for existing Agents. It does not generate Agents.
This phase composes existing backends into persistent, source-bound **offline**
adaptation cycles. It introduces no Runtime executor or execution authority.

## Responsibilities

| Responsibility | Implementation | Boundary |
|---|---|---|
| Harness generation | `HarnessSpecificationGenerator.generate`, `plan_hardware` | Existing Compatibility/requirements and immutable source identities |
| Resource proposals | `HarnessSpecificationGenerator.propose_resource_budget` | Explicit workload/overhead estimate bounded by host/quota/available RAM; unknown input stays unknown |
| Agent binding | pure `Generator.bind_agent`, read-only `PortingManager.bind_agent` adapter | Source, argv, models, I/O declarations and target fingerprint; no model deserialization or Mount |
| Adaptation coordination | `HarnessAdaptationCampaign` | Calls the existing Planner/Evaluator; checkpoints each completed cycle |
| Candidate generation | `CandidatePlanner.propose_harness_adaptation` | Allowlisted Harness resources/controls; immutable Agent code/model/argv/security fields |
| Candidate selection | `ExperimentEvaluator.pareto_harness_candidates` | Mandatory gates first, UNKNOWN exclusion, Pareto frontier, no scalar score |
| Scheduling | existing `HostHarnessManager`, typed `queue_request` adapter | Proposal alone reserves/starts nothing; real execution approval remains separate |
| Porting/dependencies | existing `PortingManager`, Resolver, Native catalog, SensorAdapter | Actual static input assessment separate from synthetic probes and Loader success |
| Persistence | existing `SQLiteHarnessStateStore` and SessionAudit | New explicit payload discriminator, atomic checkpoints, verified local chains |
| Terminal UI | existing CoreTools, ProjectChat, TaskHistory, DashboardConsole | One bounded offline campaign tool, no Shell or Runtime tool |

File reads belong to the Porting adapter. The Generator creates the binding
contract from pinned inputs without reading model bytes. `PortingManager.bind_agent`
streams model SHA verification through the existing regular-file/path checks.
External models require an explicit root and relative paths. Reading `.pt` bytes
does not imply `torch.load`, trust in pickle contents, or CPU inference success.

## Resource proposals

The proposal is a workload-plus-overhead estimate rounded to MiB, constrained by
host RAM, CPU/quota, and 75% of the supplied available RAM sample. It is not a
reservation, an inference-memory measurement, or a universal default. Overhead is
an explicit caller parameter. Missing workload/capacity returns no budget.

The campaign driver reuses `sample_admission_pool`, including ancestor cgroup
quotas and remaining memory, and labels the target LOCAL RESOURCE SIMULATION.
The fixture driver declares 64/96/256 MiB Agent-memory inputs and a 32 MiB
overhead input to exercise three different budgets. Those are **fixture calibration
parameters**, not discovered Torch/model RSS. Actual drone and MOG2 minimum RAM
remain unknown. Model file size does not establish inference RAM.

The final driver includes 44 declared frame slots of 384x288 RGB fixture data in
its initial workload estimate, giving 110/142/302 MiB fixture proposals. Evaluation
uses the independently supplied Agent/overhead/frame calibration, not a fraction
of a candidate's reservation. Each cycle retains its complete calibration and
provenance hash. Lowering a reservation cannot silently lower the modeled demand.

The existing Materializer's separately approved 3 GiB contract remains specific
to that contract. Existing Managed/legacy/scoped PSI guards are unchanged.
Host PSI is not converted into evidence of Agent OOM. No policy cap is relaxed
by a campaign candidate.

## Meaningful cycles and evaluation scope

Each cycle has a full baseline, changed candidates, exact diffs, a problem and
hypothesis, source/hardware fingerprints, observations, decision, provenance SHA,
and explicit offline approval binding. IDs/timestamps alone are not changes.
Repeated signatures cannot inflate a campaign. Completed cycle inputs cannot
change and completed cycles return stored results without invoking the Planner.

The coordinator diagnoses repair types from evaluated baseline fixture gates.
An externally supplied cause/catalog cannot override those observations. CPU,
buffer, batch and queue experiments are explicit offline optimization objectives,
not invented reports of real bottlenecks. The scenario designer supplies test
inputs, while AAH derives the diagnosis/hypothesis, candidates, and decisions.
No Host PSI reading is relabeled as Agent OOM.

Eleven scenario types exercise memory allocation, CPU tradeoffs, buffers, batch,
checkpoint loss bounds, stream pacing, Runtime tags, dependency conflicts,
sensor mapping, queues, and Native architecture. Every scenario runs against
each of the three source-bound Agent profiles. Final reporting counts only one
final campaign per source; development trials and pytest runs are not cycles.

Numeric performance values are outputs of an explicit **deterministic synthetic
constraint model**. Service latency and tail-latency proxies are not measured
P50/P95. Actual CPU, RSS, FPS, latency quantiles, startup, failure rate, Runtime
Audit and Cleanup remain `null`/UNKNOWN. The fixture adapter also calls the real
Resolver on tiny synthetic METADATA, the existing Native catalog on declared
fixture ELF rows, and the real SensorAdapter on six synthetic image bytes.
Those tests do not verify the drone's complete Dependency Lock or camera input.

Safety failures are excluded before Pareto comparison. Missing mandatory gates,
metrics or unknown artifacts cannot win a frontier. Incompatible evidence scopes,
provenance or units cannot be compared. RAM x2/x4 candidates are compared rather
than blindly increasing allocation. CPU reservation versus modeled latency may
remain a tradeoff. A single eligible frontier may be selected **OFFLINE only**;
it is revalidated in the same constraint model before checkpointing. This is not
an independent Live experiment or statistical optimization evidence.

Independent scenarios have different baselines and are not silently merged into
one best Runtime. Joint validation of any combined real Harness remains necessary.

## Chat and terminal UI

The bounded natural-language campaign route calls analysis, hardware inspection,
and `evaluate_adaptation_campaign`. Existing nine menus and CLI/JSON tools remain.
The new tool requires the existing PACKAGE review for its local SQLite outputs.
It cannot accept model-provided paths, commands, permissions, or arbitrary args.

With a preparation, callbacks record each cycle's start/completion under the
existing Task Tree. Open discovery remains indeterminate; completed children are
checkpointed. Interrupted children are marked failed. Without a valid preparation,
the tool returns BLOCKED and evaluates zero cycles. It does not choose an image,
installation policy or Agent command by guessing.

A project may pin an `adaptation-campaign-summary.json` as an existing project
artifact. Conversation view verifies its digest, source binding, OFFLINE scope
and false execution/optimization flags. This allows terminal-only evidence viewing
without re-running completed campaigns or opening another project's context.

## Reproduction

Internal offline driver (not a user-required workflow):

```text
.venv/bin/python -m scripts.run_harness_adaptation_campaign artifacts/<new-private-output>
```

It re-analyzes source fingerprints, reuses recorded metadata and exact Base
references, invokes the existing Porting/Generator path, and evaluates fixtures.
It never installs, downloads, materializes Runtime Payloads, launches Docker/ROS/
Gazebo/QEMU, imports the Agent, or runs inference. Script and implementation
revisions are checked before and after the run. Original models/source are checked
again before completion. Reuse the saved specifications for checkpoint restoration;
do not generate fresh identities and present them as a resumed campaign.

## Remaining real execution boundary

Real payload completion, content/RPATH Runtime approval, model/input Mounts,
Native imports, actual hardware fit, output quality, and Live resource measurements
are separate gates. A review with missing mandatory bindings is
`BLOCKED_NOT_REQUESTED`. Existing COMPLETE/HALTED sessions and their budgets cannot
be reused. `OPTIMIZATION_VERIFIED` stays HOLD. X86_CORE_ACCEPTED remains tied to
its original accepted revision; ARM64 stays DEFERRED and Phase6A stays
BLOCKED / INCONCLUSIVE.
