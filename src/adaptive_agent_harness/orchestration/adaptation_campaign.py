"""Compose existing Generator/Planner/Evaluator/SQLite for offline adaptation campaigns."""

from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.campaign import (
    AdaptationCampaignState,
    AdaptationCycle,
    AdaptationProblem,
    CandidateObservation,
    FixtureEnvelope,
    HarnessCandidate,
)
from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.profiles import AgentProfile, TargetProfile
from adaptive_agent_harness.contracts.scheduling import HarnessQueueRequest
from adaptive_agent_harness.optimizer.evaluator import ExperimentEvaluator
from adaptive_agent_harness.optimizer.planner import CandidatePlanner
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def fixture_dependency_diagnosis(choice: str, expected: str) -> tuple[bool | None, dict]:
    """Exercise the real Resolver on tiny synthetic METADATA, never actual Agent packages."""
    from adaptive_agent_harness.contracts.environment import DistributionMetadata
    from adaptive_agent_harness.contracts.profiles import (
        AgentProfile,
        AgentSource,
        Dependency,
        OperationalRequirements,
    )
    from adaptive_agent_harness.porting.manager import PortingManager

    if choice == "fixture-unavailable":
        return None, {"scope": "FIXTURE_METADATA", "status": "UNKNOWN"}
    version = "2.0" if choice == expected else "1.0"
    name = "offline-fixture-library"
    agent = AgentProfile(
        source=AgentSource(
            root="/INERT_FIXTURE_NO_SOURCE_EXECUTION", content_sha256="a" * 64, file_hashes={}
        ),
        requirements=OperationalRequirements(),
        dependencies=(
            Dependency(name=name, specifier=">=2", source="explicit synthetic constraint"),
        ),
    )
    metadata = DistributionMetadata(
        name=name,
        version=version,
        requires_python=">=3.12",
        requirements=(),
        sha256=content_hash({"fixture_metadata": version}),
        reference="SYNTHETIC_METADATA_NOT_A_WHEEL",
        origin="WHEEL",
    )
    lock = (f'[[package]]\nname="{name}"\nversion="{version}"\n').encode()
    result = PortingManager().reconcile_environment(
        agent,
        locks=(lock,),
        python_version="3.12.3",
        compatible_tags=("py3-none-any",),
        metadata=(metadata,),
    )
    return result.status == "SATISFIABLE", {
        "scope": "SYNTHETIC_DEPENDENCY_GRAPH_NOT_AGENT_LOCK",
        "status": result.status,
        "reasons": list(result.reasons),
        "selected_versions": result.selected_versions,
        "installation_verified": False,
    }


def fixture_native_diagnosis(choice: str, expected: str) -> tuple[bool | None, dict]:
    from adaptive_agent_harness.porting.oci_rootfs import assess_native_dependency_graph

    if choice == "fixture-unavailable":
        return None, {"scope": "DECLARED_FIXTURE_ELF_CATALOG", "status": "UNKNOWN"}
    rows = [
        {
            "path": "/fixture/extension.so",
            "sha256": "a" * 64,
            "machine": 62,
            "needed": ["libfixture.so.1"],
            "version_requirements": {},
        },
        {
            "path": "/fixture/libfixture.so.1",
            "sha256": "b" * 64,
            "machine": 62 if choice == expected else 183,
            "soname": "libfixture.so.1",
            "needed": [],
            "version_requirements": {},
            "version_definitions": [],
        },
    ]
    report = assess_native_dependency_graph(rows, (), machine=62)
    return not (
        report["architecture_mismatches"]
        or report["missing_sonames"]
        or report["consumer_architecture_mismatches"]
    ), report


def fixture_sensor_diagnosis(choice: str, expected: str) -> tuple[bool | None, dict]:
    from adaptive_agent_harness.contracts.base import known
    from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement
    from adaptive_agent_harness.porting.sensors import ImageFrame, SensorAdapter

    if choice == "fixture-unavailable":
        return None, {"scope": "SYNTHETIC_IMAGE_ADAPTER", "status": "UNKNOWN"}

    def fact(value):
        return known(value, "DECLARED_SYNTHETIC_FRAME_NOT_ROS_RECEPTION")

    fields = dict(
        kind="IMAGE",
        transport=fact("ROS2_READ_ONLY"),
        message_type=fact("sensor_msgs/msg/Image"),
        encoding=fact("bgr8"),
        width=fact(2),
        height=fact(1),
        rate_hz=fact(30.0),
        reliability=fact("BEST_EFFORT"),
        durability=fact("VOLATILE"),
        frame_id=fact("camera_optical"),
        timestamp_source=fact("ROS_HEADER"),
        synchronized=fact(False),
    )
    req = SensorRequirement(name="fixture-vision", topic=fact("/fixture/input"), **fields)
    fields["encoding"] = fact("rgb8")
    src = SensorProvision(
        name="fixture-camera",
        available=fact(True),
        topic=fact("/fixture/raw" if choice == expected else "/fixture/wrong"),
        **fields,
    )
    frame = ImageFrame(
        "/fixture/raw", "camera_optical", 123, 2, 1, "rgb8", 6, b"\x01\x02\x03\x04\x05\x06"
    )
    try:
        output = SensorAdapter(req, src).adapt(frame)
    except ValueError:
        return False, {
            "scope": "SYNTHETIC_FRAME_NOT_CAMERA_LIVE",
            "status": "INPUT_CONTRACT_MISMATCH",
        }
    passed = (
        output.topic == "/fixture/input"
        and output.data == b"\x03\x02\x01\x06\x05\x04"
        and output.stamp_ns == 123
    )
    return passed, {
        "scope": "REAL_ADAPTER_ON_SYNTHETIC_BYTES_NOT_CAMERA_LIVE",
        "input_sha256": content_hash(list(frame.data)),
        "output_sha256": content_hash(list(output.data)),
        "timestamp_preserved": output.stamp_ns == 123,
        "status": "ADAPTED" if passed else "MISMATCH",
    }


def candidate_diff(baseline: HarnessCandidate, candidate: HarnessCandidate) -> dict:
    """Report effective changes; generated IDs/timestamps do not count as adaptations."""
    return candidate.diff_from(baseline)


def io_runtime_binding(proposal: dict) -> dict:
    """Validate a Planner/Evaluator result; this produces a review binding, never a grant."""
    from adaptive_agent_harness.contracts.io_adaptation import (
        IOAdaptationInput,
        IOBinding,
        IOStrategy,
    )

    if (
        proposal.get("protocol") != "IO_ADAPTATION_PROPOSAL_V1"
        or proposal.get("execution_authority") is not False
    ):
        raise ValueError("IO_PROPOSAL_SCOPE")
    context = IOAdaptationInput.model_validate(proposal["input"])
    cycle = AdaptationCycle.model_validate(proposal["cycle"])
    if cycle.problem.kind != "IO" or cycle.problem.evidence_sha256 != content_hash(
        context.model_dump(mode="json")
    ):
        raise ValueError("IO_PROPOSAL_EVIDENCE_CHANGED")
    if (
        cycle.baseline.binding.agent_source_sha256 != context.agent_source_sha256
        or cycle.baseline.binding.hardware_sha256 != context.target_hardware_sha256
    ):
        raise ValueError("IO_PROPOSAL_AGENT_HARDWARE_CHANGED")
    expected = CandidatePlanner().propose_io_adaptation(
        cycle.baseline,
        context.profile,
        observed_pressure_seconds=context.tail_pressure_seconds,
        wait_context=context,
    )
    if expected != cycle.candidates:
        raise ValueError("IO_PROPOSAL_CANDIDATES_CHANGED")
    evaluator = ExperimentEvaluator()
    fresh = tuple(
        evaluator.evaluate_io_candidate(c, context) for c in (cycle.baseline, *cycle.candidates)
    )
    for actual, wanted in zip(cycle.observations, fresh, strict=True):
        if actual.model_dump(exclude={"created_at"}) != wanted.model_dump(exclude={"created_at"}):
            raise ValueError("IO_PROPOSAL_OBSERVATIONS_CHANGED")
    if evaluator.select_io_candidates(fresh) != cycle.decision:
        raise ValueError("IO_PROPOSAL_SELECTION_CHANGED")
    selected = next(
        (
            c
            for c in cycle.candidates
            if content_hash(c.model_dump(mode="json")) == cycle.decision["review_candidate_sha256"]
        ),
        None,
    )
    if selected is None:
        raise ValueError("IO_PROPOSAL_NO_SELECTED_ADAPTATION")
    strategy = IOStrategy.from_controls(selected.controls)
    if not strategy.supported:
        raise ValueError("IO_PROPOSAL_NOT_IMPLEMENTED")
    binding = IOBinding(
        storage_sha256=context.profile.fingerprint,
        hardware_sha256=context.profile.hardware_fingerprint,
        candidate_sha256=content_hash(selected.model_dump(mode="json")),
        strategy_sha256=content_hash(strategy.model_dump()),
    )
    return {
        "strategy": strategy.model_dump(),
        "binding": binding.model_dump(),
        "profile": context.profile.model_dump(),
        "agent_source_sha256": selected.binding.agent_source_sha256,
        "target_hardware_sha256": selected.binding.hardware_sha256,
        "proposal_sha256": content_hash(proposal),
        "payload_requirements": {
            "bytes": context.payload_bytes,
            "files": context.payload_files,
            "maximum_seconds": context.maximum_seconds,
        },
        "execution_authority": False,
    }


def evaluate_fixture(
    candidate: HarnessCandidate, envelope: FixtureEnvelope
) -> CandidateObservation:
    """Deterministic constraint model. No subprocess, Agent import, or measured FPS."""
    candidate = HarnessCandidate.model_validate_json(candidate.model_dump_json())
    envelope = FixtureEnvelope.model_validate_json(envelope.model_dump_json())
    if (candidate.binding.agent_source_sha256, candidate.binding.hardware_sha256) != (
        envelope.agent_source_sha256,
        envelope.hardware_sha256,
    ):
        raise ValueError("CAMPAIGN_FIXTURE_BINDING_CHANGED")
    c, limits = candidate.controls, candidate.specification.resource_limits
    if limits is None or limits.cpu_cores is None or limits.ram_bytes is None:
        raise ValueError("CAMPAIGN_RESOURCE_LIMIT_UNKNOWN")
    memory = (
        envelope.agent_bytes
        + envelope.overhead_bytes
        + envelope.frame_bytes * (c["buffer"] + c["batch"] + c["queue"])
    )
    p50 = envelope.frame_ms * (1 + c["queue"] / 16) / limits.cpu_cores
    p95 = p50 * (1 + c["buffer"] / 128)
    from packaging.tags import parse_tag

    runtime_tag = (
        "cp312-cp312-manylinux_2_17_x86_64"
        if c["runtime"] == envelope.valid_runtime
        else "cp311-cp311-manylinux_2_17_aarch64"
    )
    runtime_fit = (
        bool(parse_tag(runtime_tag) & parse_tag("cp312-cp312-manylinux_2_17_x86_64"))
        if c["runtime"] != "fixture-unavailable"
        else None
    )
    dependencies, dependency_report = fixture_dependency_diagnosis(
        c["dependencies"], envelope.valid_dependencies
    )
    native, native_report = fixture_native_diagnosis(c["base"], envelope.valid_base)
    sensor, sensor_report = fixture_sensor_diagnosis(c["topic"], envelope.valid_topic)
    gates = {
        "hardware_capacity": limits.cpu_cores <= envelope.cpu_capacity
        and limits.ram_bytes <= envelope.ram_capacity_bytes,
        "memory_fit": memory <= limits.ram_bytes,
        "runtime": runtime_fit,
        "dependencies": dependencies,
        "input_contract": sensor,
        "native_abi": native,
        "checkpoint": c["checkpoint"] <= envelope.maximum_checkpoint,
        "io_budget": c["stream_rate"] <= envelope.maximum_stream_rate,
        # These are inert model invariants, not actual runtime cleanup/Audit success.
        "agent_unchanged": True,
        "inert_only": not candidate.execution_authority,
    }
    return CandidateObservation(
        candidate_sha256=content_hash(candidate.model_dump(mode="json")),
        evidence_scope="OFFLINE_FIXTURE",
        gates=gates,
        metrics={
            "memory_peak_model": float(memory),
            "reserved_cpu": limits.cpu_cores,
            "service_latency_model": p50,
            "tail_latency_proxy_model": p95,
            "reserved_ram": float(limits.ram_bytes),
            "throughput_model": 1000 / p50,
            "checkpoint_loss_bound_model": float(c["checkpoint"]),
        },
        units={
            "memory_peak_model": "bytes",
            "reserved_cpu": "cores",
            "service_latency_model": "ms",
            "tail_latency_proxy_model": "ms",
            "reserved_ram": "bytes",
            "throughput_model": "frames/s",
            "checkpoint_loss_bound_model": "files",
        },
        provenance_sha256=content_hash(envelope.model_dump(mode="json")),
        diagnostics={
            "dependencies": dependency_report,
            "native": native_report,
            "sensor_adapter": sensor_report,
            "runtime": {
                "scope": "FIXTURE_WHEEL_TAG_NOT_LOADER_IMPORT",
                "tag": runtime_tag,
                "compatible": runtime_fit,
            },
            "actual_runtime": {
                "cpu_usage_percent": None,
                "memory_peak_bytes": None,
                "latency_p50_ms": None,
                "latency_p95_ms": None,
                "throughput_fps": None,
                "startup_time_seconds": None,
                "failure_rate": None,
                "cleanup": None,
                "audit": None,
            },
        },
    )


def diagnose_fixture_problem(
    baseline: HarnessCandidate, envelope: FixtureEnvelope, *, goal: str | None = None
) -> AdaptationProblem:
    """Infer a repair from observed fixture gates, never from host PSI or an Agent name."""
    observed = evaluate_fixture(baseline, envelope)
    mapping = {
        "memory_fit": "MEMORY",
        "checkpoint": "CHECKPOINT",
        "io_budget": "IO",
        "runtime": "RUNTIME",
        "dependencies": "DEPENDENCY",
        "input_contract": "TOPIC",
        "native_abi": "ABI",
    }
    if observed.gates["hardware_capacity"] is not True:
        raise ValueError("CAMPAIGN_HARDWARE_LIMITATION")
    failure = next((gate for gate in mapping if observed.gates[gate] is False), None)
    if failure:
        kind = mapping[failure]
        hypothesis = f"AAH offline diagnosis: {failure} failed in the declared constraint model; propose a Harness-only repair. Not a real Agent failure attribution."
    elif any(v is None for v in observed.gates.values()):
        raise ValueError("CAMPAIGN_REQUIREMENT_UNKNOWN")
    elif goal in {"CPU", "BUFFER", "BATCH", "QUEUE"}:
        kind = goal
        hypothesis = f"AAH offline hypothesis: evaluate declared {goal} resource/latency tradeoff; no measured bottleneck or optimization claim."
    else:
        raise ValueError("CAMPAIGN_NO_OBSERVED_REPAIR_OR_EXPLICIT_GOAL")
    field = {
        "RUNTIME": "valid_runtime",
        "DEPENDENCY": "valid_dependencies",
        "TOPIC": "valid_topic",
        "ABI": "valid_base",
    }.get(kind)
    return AdaptationProblem(
        kind=kind,
        evidence_sha256=content_hash(envelope.model_dump(mode="json")),
        hypothesis=hypothesis,
        alternatives=(getattr(envelope, field), "fixture-unavailable") if field else (),
        scope="OFFLINE_FIXTURE",
    )


def pin_campaign_selection(cycle: AdaptationCycle) -> dict:
    """Export the existing evaluated pair without selecting a new winner or granting Live."""
    cycle = AdaptationCycle.model_validate_json(cycle.model_dump_json())
    comparison = ExperimentEvaluator().pareto_harness_candidates(
        cycle.observations,
        required_gates=tuple(cycle.observations[0].gates),
        objectives={
            "memory_peak_model": "min",
            "reserved_cpu": "min",
            "tail_latency_proxy_model": "min",
            "reserved_ram": "min",
            "checkpoint_loss_bound_model": "min",
        },
    )
    if cycle.decision.get("disposition") != "ADOPT_OFFLINE" or any(
        comparison[key] != cycle.decision.get(key) for key in ("frontier", "rejected", "unknown")
    ):
        raise ValueError("CAMPAIGN_SELECTION_NOT_PINNABLE")
    if len(comparison["frontier"]) != 1:
        raise ValueError("CAMPAIGN_SELECTION_NOT_UNIQUE")
    selected_sha = comparison["frontier"][0]
    selected = next(
        (c for c in cycle.candidates if content_hash(c.model_dump(mode="json")) == selected_sha),
        None,
    )
    if selected is None:
        raise ValueError("CAMPAIGN_SELECTION_NOT_ADAPTED")
    check = cycle.decision.get("post_selection_revalidation", {})
    if (
        check.get("candidate_sha256") != selected_sha
        or check.get("passed") is not True
        or check.get("observation_sha256")
        not in {
            content_hash(o.model_dump(mode="json"))
            for o in cycle.observations
            if o.candidate_sha256 == selected_sha
        }
    ):
        raise ValueError("CAMPAIGN_SELECTION_REVALIDATION_CHANGED")
    return {
        "cycle_id": cycle.cycle_id,
        "cycle_sha256": content_hash(cycle.model_dump(mode="json")),
        "agent_source_sha256": selected.binding.agent_source_sha256,
        "hardware_sha256": selected.binding.hardware_sha256,
        "baseline": cycle.baseline.model_dump(mode="json"),
        "adapted": selected.model_dump(mode="json"),
        "adapted_sha256": selected_sha,
        "candidate_diff": selected.diff_from(cycle.baseline),
        "selection_origin": "AAH_EXISTING_EVALUATOR_OFFLINE_SELECTION_RECHECKED",
        "scope": "PINNED_OFFLINE_PAIR_NOT_RUNTIME_OR_OPTIMIZATION_PROOF",
        "joint_candidate_composition": False,
        "execution_authority": False,
        "runtime_ready": False,
        "optimization_verified": False,
    }


class HarnessAdaptationCampaign:
    """One coordinator, reusing existing algorithms and durable store; no Live executor."""

    def __init__(self, path: Path, campaign_id: str) -> None:
        self.path, self.campaign_id = path.absolute(), campaign_id

    def load(self) -> AdaptationCampaignState:
        if not self.path.exists():
            return AdaptationCampaignState(campaign_id=self.campaign_id)
        with SQLiteHarnessStateStore(self.path, read_only=True) as store:
            state = store.load()
        if not isinstance(state, AdaptationCampaignState) or state.campaign_id != self.campaign_id:
            raise ValueError("CAMPAIGN_STORE_BINDING_CHANGED")
        return state

    def evaluate_io(self, cycle_id, baseline, context, *, progress=None):
        """Persist one storage-bound portfolio through the existing Planner/Pareto/store."""
        from adaptive_agent_harness.contracts.io_adaptation import IOAdaptationInput

        context = IOAdaptationInput.model_validate(context)
        baseline = HarnessCandidate.model_validate_json(baseline.model_dump_json())
        if (
            baseline.binding.agent_source_sha256 != context.agent_source_sha256
            or baseline.binding.hardware_sha256 != context.target_hardware_sha256
        ):
            raise ValueError("IO_CAMPAIGN_AGENT_HARDWARE_CHANGED")
        state = self.load()
        fingerprint = content_hash(context.model_dump(mode="json"))
        old = next((c for c in state.cycles if c.cycle_id == cycle_id), None)
        if old:
            if old.problem.evidence_sha256 != fingerprint or old.baseline != baseline:
                raise ValueError("IO_CAMPAIGN_COMPLETED_CONTEXT_CHANGED")
            return old
        candidates = CandidatePlanner().propose_io_adaptation(
            baseline,
            context.profile,
            observed_pressure_seconds=context.tail_pressure_seconds,
            wait_context=context,
        )
        if len(candidates) < 10:
            raise ValueError("IO_CAMPAIGN_TOO_FEW_DISTINCT_STRATEGIES")
        evaluator = ExperimentEvaluator()
        evaluated = []
        for index, candidate in enumerate((baseline, *candidates)):
            key = cycle_id + "-candidate-" + str(index)
            if progress:
                progress({"event": "cycle-start", "cycle_id": key, "problem": "IO"})
            observation = evaluator.evaluate_io_candidate(candidate, context)
            evaluated.append(observation)
            if progress:
                progress(
                    {
                        "event": "cycle-completed",
                        "cycle_id": key,
                        "decision": observation.gates,
                        "scope": context.evidence_scope,
                    }
                )
        observations = tuple(evaluated)
        decision = evaluator.select_io_candidates(observations)
        problem = AdaptationProblem(
            kind="IO",
            evidence_sha256=fingerprint,
            hypothesis="Storage-bound I/O pacing and immutable resume; recorded Host PSI is exogenous",
            scope=context.evidence_scope,
        )
        cycle = AdaptationCycle(
            cycle_id=cycle_id,
            baseline=baseline,
            problem=problem,
            candidates=candidates,
            observations=observations,
            decision=decision,
            candidate_diffs=tuple(c.diff_from(baseline) for c in candidates),
            evaluation_scope=context.evidence_scope,
        )
        updated = AdaptationCampaignState(
            campaign_id=self.campaign_id,
            cycles=(*state.cycles, cycle),
            reports=SessionAudit(
                audit=(
                    *state.reports.audit,
                    SessionEvent(
                        sequence=len(state.reports.audit) + 1,
                        kind="TOOL_RESULT",
                        subject_sha256=content_hash(cycle.model_dump(mode="json")),
                    ),
                )
            ),
        )
        with SQLiteHarnessStateStore(self.path) as store:
            current = store.load()
            if current is not None and current != state:
                raise ValueError("IO_CAMPAIGN_CONCURRENT_CHANGE")
            store.save(updated, operation="CHECKPOINT")
        return cycle

    def evaluate(
        self,
        cycle_id: str,
        baseline: HarnessCandidate,
        problem: AdaptationProblem,
        envelope: FixtureEnvelope,
    ) -> AdaptationCycle:
        state = self.load()
        old = next((c for c in state.cycles if c.cycle_id == cycle_id), None)
        if old:
            if (
                content_hash(old.baseline.model_dump(mode="json"))
                != content_hash(baseline.model_dump(mode="json"))
                or content_hash(old.problem.model_dump(mode="json"))
                != content_hash(problem.model_dump(mode="json"))
                or old.observations[0].provenance_sha256
                != content_hash(envelope.model_dump(mode="json"))
            ):
                raise ValueError("CAMPAIGN_COMPLETED_INPUT_CHANGED")
            return old  # No re-evaluation or duplicated completion after restart.
        if problem.scope != "OFFLINE_FIXTURE" or problem.evidence_sha256 != content_hash(
            envelope.model_dump(mode="json")
        ):
            raise ValueError("CAMPAIGN_FIXTURE_PROVENANCE_REQUIRED")
        diagnosed = diagnose_fixture_problem(baseline, envelope, goal=problem.kind)
        if diagnosed.kind != problem.kind or diagnosed.alternatives != problem.alternatives:
            raise ValueError("CAMPAIGN_CAUSE_OR_CATALOG_MISMATCH")
        candidates = CandidatePlanner().propose_harness_adaptation(baseline, problem)
        if not candidates:
            raise ValueError("CAMPAIGN_NO_MEANINGFUL_CANDIDATE")
        observations = tuple(evaluate_fixture(c, envelope) for c in (baseline, *candidates))
        decision = ExperimentEvaluator().pareto_harness_candidates(
            observations,
            required_gates=tuple(observations[0].gates),
            objectives={
                "memory_peak_model": "min",
                "reserved_cpu": "min",
                "tail_latency_proxy_model": "min",
                "reserved_ram": "min",
                "checkpoint_loss_bound_model": "min",
            },
        )
        base_sha = observations[0].candidate_sha256
        selected = decision["frontier"]
        decision["disposition"] = (
            "ADOPT_OFFLINE"
            if len(selected) == 1 and selected[0] != base_sha
            else "REJECT"
            if all(o.candidate_sha256 in decision["rejected"] for o in observations[1:])
            else "HOLD"
        )
        decision["diagnosis"] = {
            "origin": "AAH_AUTOMATED",
            "kind": diagnosed.kind,
            "hypothesis": diagnosed.hypothesis,
            "scope": "OBSERVED_FIXTURE_GATES_OR_EXPLICIT_FIXTURE_OBJECTIVE_NOT_LIVE_ATTRIBUTION",
        }
        if decision["disposition"] == "ADOPT_OFFLINE":
            chosen = next(
                c for c in candidates if content_hash(c.model_dump(mode="json")) == selected[0]
            )
            checked = evaluate_fixture(chosen, envelope)
            if not all(v is True for v in checked.gates.values()):
                raise ValueError("CAMPAIGN_SELECTED_REVALIDATION_FAILED")
            decision["post_selection_revalidation"] = {
                "candidate_sha256": checked.candidate_sha256,
                "observation_sha256": content_hash(checked.model_dump(mode="json")),
                "scope": "SAME_OFFLINE_CONSTRAINT_MODEL_NOT_INDEPENDENT_LIVE_PROOF",
                "passed": True,
            }
        cycle = AdaptationCycle(
            cycle_id=cycle_id,
            problem=problem,
            baseline=baseline,
            candidates=candidates,
            observations=observations,
            decision=decision,
            candidate_diffs=tuple(candidate_diff(baseline, c) for c in candidates),
            evaluation_scope="OFFLINE_FIXTURE",
            fixture=envelope,
        )
        updated = AdaptationCampaignState(
            campaign_id=self.campaign_id,
            cycles=(*state.cycles, cycle),
            reports=SessionAudit(
                audit=(
                    *state.reports.audit,
                    SessionEvent(
                        sequence=len(state.reports.audit) + 1,
                        kind="TOOL_RESULT",
                        subject_sha256=content_hash(cycle.model_dump(mode="json")),
                    ),
                )
            ),
        )
        with SQLiteHarnessStateStore(self.path) as store:
            current = store.load()
            if current is not None and current != state:
                raise ValueError("CAMPAIGN_CONCURRENT_CHANGE")
            store.save(updated, operation="CHECKPOINT")
        return cycle


def fixture_campaign(
    specification: ContainerHarnessSpecification,
    agent: AgentProfile,
    target: TargetProfile,
    *,
    path: Path,
    campaign_id: str,
    progress: Callable[[AdaptationCycle], None] | None = None,
    on_start: Callable[[str, str], None] | None = None,
    model_files: dict[str, str] | None = None,
    model_root: Path | str | None = None,
    fixture_workload: dict | None = None,
) -> AdaptationCampaignState:
    """Exercise generic constraints against source-bound fixture envelopes, never real inference."""
    from adaptive_agent_harness.porting.manager import PortingManager

    binding = PortingManager().bind_agent(
        specification,
        agent,
        io_contract={"scope": "OFFLINE_FIXTURE_INPUT_NOT_REAL_CAMERA"},
        model_files=model_files,
        model_root=model_root,
    )
    limits = specification.resource_limits
    capacity = target.simulated_limits or limits
    if (
        capacity is None
        or capacity.cpu_cores is None
        or capacity.ram_bytes is None
        or limits is None
    ):
        raise ValueError("CAMPAIGN_EXPLICIT_TARGET_BUDGET_REQUIRED")
    controls = {
        "buffer": 32,
        "batch": 4,
        "queue": 8,
        "checkpoint": 64,
        "stream_rate": 8 * 1024**2,
        "runtime": "fixture-cpu",
        "dependencies": "fixture-resolved",
        "topic": "fixture-camera",
        "base": "fixture-matching-abi",
    }
    baseline = HarnessCandidate(specification=specification, binding=binding, controls=controls)
    workload = fixture_workload or {
        "agent_bytes": 16 * 1024**2,
        "overhead_bytes": 8 * 1024**2,
        "frame_bytes": 384 * 288 * 3,
        "frame_ms": 30,
    }
    envelope = FixtureEnvelope(
        agent_source_sha256=agent.source.content_sha256,
        hardware_sha256=binding.hardware_sha256,
        cpu_capacity=capacity.cpu_cores,
        ram_capacity_bytes=capacity.ram_bytes,
        **workload,
        valid_runtime=controls["runtime"],
        valid_dependencies=controls["dependencies"],
        valid_topic=controls["topic"],
        valid_base=controls["base"],
        maximum_checkpoint=64,
        maximum_stream_rate=8 * 1024**2,
    )
    manager = HarnessAdaptationCampaign(path, campaign_id)
    completed = {c.cycle_id: c for c in manager.load().cycles}
    completed_ids = set(completed)
    for index, kind in enumerate(
        (
            "MEMORY",
            "CPU",
            "BUFFER",
            "BATCH",
            "CHECKPOINT",
            "IO",
            "RUNTIME",
            "DEPENDENCY",
            "TOPIC",
            "QUEUE",
            "ABI",
        ),
        1,
    ):
        data = baseline.model_dump(mode="json")
        if kind == "MEMORY":
            import math

            demand = (
                envelope.agent_bytes
                + envelope.overhead_bytes
                + envelope.frame_bytes
                * (controls["buffer"] + controls["batch"] + controls["queue"])
            )
            data["specification"]["resource_limits"]["ram_bytes"] = (
                math.ceil(demand / 2 / 1024**2) * 1024**2
            )
            data["binding"]["specification_sha256"] = content_hash(data["specification"])
        elif kind == "CPU":
            data["specification"]["resource_limits"]["cpu_cores"] = float(
                max(0.25, capacity.cpu_cores / 2)
            )
            data["binding"]["specification_sha256"] = content_hash(data["specification"])
        elif kind in {"CHECKPOINT", "IO"}:
            data["controls"]["checkpoint" if kind == "CHECKPOINT" else "stream_rate"] *= 2
        elif kind in {"RUNTIME", "DEPENDENCY", "TOPIC", "ABI"}:
            field = {
                "RUNTIME": "runtime",
                "DEPENDENCY": "dependencies",
                "TOPIC": "topic",
                "ABI": "base",
            }[kind]
            data["controls"][field] = "fixture-mismatch"
        candidate = HarnessCandidate.model_validate(data)
        cycle_id = f"{agent.source.content_sha256[:12]}-{index:02d}-{kind}"
        problem = (
            completed[cycle_id].problem
            if cycle_id in completed
            else diagnose_fixture_problem(candidate, envelope, goal=kind)
        )
        if problem.kind != kind:
            raise ValueError("CAMPAIGN_SCENARIO_DIAGNOSIS_MISMATCH")
        if on_start and cycle_id not in completed_ids:
            on_start(cycle_id, kind)
        cycle = manager.evaluate(cycle_id, candidate, problem, envelope)
        if progress and cycle_id not in completed_ids:
            progress(cycle)
    return manager.load()


def queue_request(candidate: HarnessCandidate, run_id: UUID) -> HarnessQueueRequest:
    """Reuse the Scheduler request contract; this function reserves or starts nothing."""
    from adaptive_agent_harness.contracts.scheduling import HarnessQueueRequest

    candidate = HarnessCandidate.model_validate_json(candidate.model_dump_json())
    return HarnessQueueRequest(
        harness_id=candidate.specification.harness_id,
        run_id=run_id,
        limits=candidate.specification.resource_limits,
    )


def campaign_summary(state: AdaptationCampaignState) -> dict:
    """Terminal-safe checkpoint summary, including exact references and unmeasured fields."""
    state = AdaptationCampaignState.model_validate_json(state.model_dump_json())
    sources = {c.baseline.binding.agent_source_sha256 for c in state.cycles}
    if len(sources) != 1:
        raise ValueError("CAMPAIGN_SUMMARY_SINGLE_SOURCE_REQUIRED")
    return {
        "campaign_id": state.campaign_id,
        "agent_source_sha256": next(iter(sources)),
        "scope": "OFFLINE_FIXTURE",
        "evaluated_cycles": len(state.cycles),
        "execution_authority": False,
        "optimization_verified": False,
        "actual_runtime_metrics": "UNKNOWN",
        "cycles": [
            {
                "cycle_id": c.cycle_id,
                "kind": c.problem.kind,
                "diffs": c.candidate_diffs,
                "decision": c.decision["disposition"],
                "frontier": c.decision["frontier"],
                "evidence_sha256": content_hash(c.model_dump(mode="json")),
            }
            for c in state.cycles
        ],
    }
