"""Compose existing Core, maps, telemetry, evaluator and SQLite; no hidden dispatch."""

import hashlib
import json
from pathlib import Path
from typing import Any

from adaptive_agent_harness.analyzer import AgentAnalyzer, CompatibilityEngine
from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash
from adaptive_agent_harness.contracts.harness import (
    ContainerHarnessRequest,
    ContainerHarnessSpecification,
)
from adaptive_agent_harness.contracts.integration import hashlib_specification
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.runtime import BaselineResult
from adaptive_agent_harness.contracts.simulation_incubation import (
    AgentProcessingEvent,
    SimulationIncubationPlan,
    SimulationIncubationRequest,
    SimulationIncubationState,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator
from adaptive_agent_harness.optimizer.evaluator import ExperimentEvaluator
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.user_world import inspect_user_world, inspect_world_resources
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def read_bound_json(path: Path, digest: str, *, maximum: int = 4 * 1024**2) -> dict:
    raw, _ = read_regular(path.parent, path.name, maximum, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("SIMULATION_EVIDENCE_HASH_CHANGED")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("SIMULATION_EVIDENCE_OBJECT_REQUIRED")
    return result


def prepare_simulation_incubation(
    request: SimulationIncubationRequest,
) -> SimulationIncubationState:
    """Read-only preparation. Neither Agent imports nor Docker commands are used."""
    request = SimulationIncubationRequest.model_validate_json(request.model_dump_json())
    project = Path(request.project_root)
    source = Path(request.agent.source_root)
    for path in (project, source, Path(request.world_resource_root)):
        if not path.is_absolute():
            raise ValueError("SIMULATION_ABSOLUTE_ROOT_REQUIRED")
        no_symlink_ancestors(path)
    if source.is_relative_to(project / "tests/fixtures") and request.agent.origin != "FIXTURE":
        raise ValueError("REPOSITORY_FIXTURE_CANNOT_BECOME_USER_AGENT")
    raw, _ = read_regular(source, request.agent.entrypoint, 4 * 1024**2, reject_hardlinks=True)
    profile = AgentAnalyzer().analyze(
        source,
        agent_id=request.agent.agent_id,
        operational_requirements=request.agent.requirements,
        include_requirement_analysis=True,
    )
    runtime = request.runtime.local_runtime
    prior = read_bound_json(Path(request.phase13_report_path), request.phase13_report_sha256)
    accepted = read_bound_json(
        Path(request.acceptance_receipt_path), request.acceptance_receipt_sha256
    )
    if (
        prior.get("status") != "AAH_TELEMETRY_E2E_VERIFIED"
        or prior.get("preservation", {}).get("image_id") != runtime.image_id
        or prior.get("cleanup", {}).get("owned_container_residuals") != 0
        or accepted.get("status") != "RUNTIME_OCI_IMAGE_VERIFIED"
        or accepted.get("image_id") != runtime.image_id
        or accepted.get("source_manifest_sha256") != runtime.bundle_manifest_sha256
    ):
        raise ValueError("QUALIFIED_RUNTIME_OR_PRIOR_RECEIPT_CHANGED")
    if request.world_kind == "USER":
        expected_root = project / "maps"
        if Path(request.world_resource_root) != expected_root:
            raise ValueError("USER_WORLD_MUST_USE_PROJECT_MAPS")
        world = inspect_user_world(project, request.selected_world, request.capabilities)
    else:
        inventory = read_bound_json(
            Path(request.runtime_inventory_path), request.runtime_inventory_sha256
        )
        if content_hash(inventory) != runtime.context_sha256:
            raise ValueError("DEFAULT_WORLD_INVENTORY_NOT_QUALIFIED")
        world = inspect_world_resources(
            Path(request.world_resource_root), request.selected_world, request.capabilities
        )
        for resource in world.resources:
            entry = inventory.get("runtime/" + resource.path)
            if (
                not entry
                or entry.get("kind") != "regular"
                or entry.get("sha256") != resource.sha256
            ):
                raise ValueError("DEFAULT_WORLD_CONTENT_CHANGED")
    core = CompatibilityEngine().assess(profile, request.target)
    generator = HarnessSpecificationGenerator()
    if request.harness_request.argv != request.agent.argv and not request.standalone_harness:
        raise ValueError("AGENT_AND_HARNESS_ENTRYPOINT_DIFFER")
    specification = generator.generate(
        profile, request.target, request.host, core, request.harness_request
    )
    hardware = generator.plan_hardware(profile, request.target)
    porting = PortingManager().plan_connections(profile, request.target, hardware)
    blockers = []
    if core.verdict.value != "FIT":
        blockers.append("CORE_FIT_REQUIRED")
    if (
        request.agent.entrypoint not in profile.source.file_hashes
        or profile.source.file_hashes[request.agent.entrypoint] != hashlib.sha256(raw).hexdigest()
    ):
        blockers.append("ENTRYPOINT_RUNTIME_SOURCE_CLOSURE_UNKNOWN")
    allowed = {t.topic: t.ros_type for t in request.runtime.topics}
    if any(
        allowed.get(topic) != ros_type for topic, ros_type in request.agent.input_topics.items()
    ):
        blockers.append("AGENT_TOPIC_VERSION_OR_TYPE_MISMATCH")
    if request.agent.dependencies:
        blockers.append("USER_AGENT_DEPENDENCIES_NOT_VERIFIED_IN_IMAGE")
    if request.agent.origin == "USER":
        blockers.append("USER_AGENT_READONLY_EXECUTOR_REVIEW_REQUIRED")
    if request.world_kind == "USER":
        blockers.append("USER_WORLD_RUNTIME_MOUNT_AND_DISCOVERY_REVIEW_REQUIRED")
    if request.agent.execution_kind != "ROS2" or request.agent.input_transport != "ROS2_READ_ONLY":
        blockers.append("AGENT_PROTOCOL_ADAPTER_REVIEW_REQUIRED")
    limitations = (
        "PRIOR_RUNTIME_SUCCESS_IS_NOT_PHASE14_AGENT_OR_MAP_LIVE_EVIDENCE",
        "USER_AGENT_NOT_PROVIDED_USING_FIXTURE"
        if request.agent.origin == "FIXTURE"
        else "USER_AGENT_EXECUTION_NOT_VERIFIED",
        "USER_MAP_NOT_PROVIDED_USING_VERIFIED_DEFAULT"
        if request.world_kind == "VERIFIED_DEFAULT"
        else "USER_MAP_LIVE_NOT_VERIFIED",
        "REQUESTED_RESOURCES_ARE_NOT_CURRENTLY_ENFORCED",
        "ARM64_BUILD_EXECUTION_GPU_NPU_POWER_THERMAL_DRIVERS_SENSORS_UNKNOWN",
        "ABSOLUTE_LATENCY_AND_PUBLISHER_LOSS_UNKNOWN",
    )
    plan = SimulationIncubationPlan(
        request=request,
        request_sha256=content_hash(request.model_dump(mode="json")),
        agent=profile,
        world=world,
        world_sha256=content_hash(world.model_dump(mode="json")),
        specification=specification,
        hardware_plan=hardware,
        porting_plan=porting,
        blockers=tuple(blockers),
        limitations=limitations,
        execution_readiness="BLOCKED" if blockers else "REVIEW_REQUIRED",
    )
    event = SessionEvent(
        sequence=1, kind="OPEN", subject_sha256=content_hash(plan.model_dump(mode="json"))
    )
    return SimulationIncubationState(
        objective=request.objective, plan=plan, reports=SessionAudit(audit=(event,))
    )


def checkpoint_simulation(state: SimulationIncubationState, path: Path) -> None:
    """The existing store preserves its commit/audit chain and exclusive writer rules."""
    with SQLiteHarnessStateStore(path) as store:
        previous = store.load()
        if previous is not None and not isinstance(previous, SimulationIncubationState):
            raise ValueError("SIMULATION_CHECKPOINT_PAYLOAD_CHANGE_DENIED")
        if previous is not None and previous.session_id != state.session_id:
            raise ValueError("SIMULATION_CHECKPOINT_SESSION_CHANGE_DENIED")
        if previous is not None and content_hash(
            previous.plan.model_dump(mode="json")
        ) != content_hash(state.plan.model_dump(mode="json")):
            raise ValueError("SIMULATION_CHECKPOINT_PLAN_REBIND_DENIED")
        if (
            previous is not None
            and state.live_runs[: len(previous.live_runs)] != previous.live_runs
        ):
            raise ValueError("SIMULATION_LIVE_HISTORY_REWRITE_DENIED")
        if previous is not None and previous.benchmark_trial is not None:
            old, new = previous.benchmark_trial, state.benchmark_trial
            capture_binding = (
                new is not None
                and old.plan.input_sha256 is None
                and not old.runs
                and not new.runs
                and new.plan.input_sha256 is not None
                and old.plan.model_dump(exclude={"input_sha256", "capture_receipt_sha256"})
                == new.plan.model_dump(exclude={"input_sha256", "capture_receipt_sha256"})
            )
            if (
                new is None
                or (new.plan != old.plan and not capture_binding)
                or new.runs[: len(old.runs)] != old.runs
            ):
                raise ValueError("SIMULATION_BENCHMARK_HISTORY_REWRITE_DENIED")
        store.save(state, operation="CHECKPOINT")


def inspect_simulation(path: Path) -> SimulationIncubationState:
    with SQLiteHarnessStateStore(path, read_only=True) as store:
        state = store.load()
        if not isinstance(state, SimulationIncubationState):
            raise ValueError("SIMULATION_INCUBATION_CHECKPOINT_REQUIRED")
        return state


def record_agent_processing(
    state: SimulationIncubationState,
    execution: BaselineResult,
    input_ids: tuple[int, ...],
    events: tuple[AgentProcessingEvent, ...],
    *,
    complete_local_input_capture: bool = False,
) -> SimulationIncubationState:
    """Capture trusted Runner results, including clean failed attempts, before comparison."""
    from adaptive_agent_harness.benchmark.simulation_agent import collect_agent_processing

    execution = BaselineResult.model_validate_json(execution.model_dump_json())
    if (
        execution.benchmark.agent_id != state.plan.agent.agent_id
        or execution.benchmark.agent_source_sha256 != state.plan.agent.source.content_sha256
        or execution.runtime.image_id != state.plan.request.runtime.local_runtime.image_id
        or execution.benchmark.conditions.simulation_fingerprints.get("simulation_world")
        != state.plan.world_sha256
        or execution.benchmark.conditions.simulation_fingerprints.get("simulation_input")
        != state.plan.request.baseline.input_sha256
    ):
        raise ValueError("SIMULATION_COLLECTOR_AGENT_CHANGED")
    if execution.runtime.run_id in {c.run_id for c in state.collections}:
        raise ValueError("SIMULATION_COLLECTION_DUPLICATE_RUN")
    collection = collect_agent_processing(
        state.plan.request.agent,
        execution.runtime.run_id,
        input_ids,
        events,
        execution=execution,
        complete_local_input_capture=complete_local_input_capture,
    )
    failed = collection.runtime_outcome in ("FAILED", "TIMED_OUT")
    event = SessionEvent(
        sequence=len(state.reports.audit) + 1,
        kind="ERROR" if failed else "RESPONSE",
        subject_sha256=content_hash(state.plan.model_dump(mode="json")),
        result_sha256=content_hash(collection.model_dump(mode="json")),
        approval_reference=execution.approval.approval_id,
    )
    observations = {r.run_id: r for r in state.observations}
    previous = observations.get(execution.benchmark.run_id)
    if previous is not None and previous != execution.benchmark:
        raise ValueError("SIMULATION_MEASURED_RECORD_REWRITE_DENIED")
    observations[execution.benchmark.run_id] = execution.benchmark
    return SimulationIncubationState.model_validate(
        {
            **state.model_dump(mode="json"),
            "stage": "BLOCKED" if failed else "BASELINE_RECORDED",
            "observations": [r.model_dump(mode="json") for r in observations.values()],
            "collections": [
                *(c.model_dump(mode="json") for c in state.collections),
                collection.model_dump(mode="json"),
            ],
            "reports": SessionAudit(audit=(*state.reports.audit, event)).model_dump(mode="json"),
        }
    )


def evaluate_simulation_adaptation(
    state: SimulationIncubationState,
    baseline: tuple[BaselineResult, ...],
    adapted: tuple[BaselineResult, ...],
    *,
    adapted_specification: ContainerHarnessSpecification | None = None,
) -> SimulationIncubationState:
    """Only bound measured execution records reach the existing strict evaluator."""
    plan = state.plan
    if not plan.request.benchmark_requested:
        raise ValueError("BENCHMARK_NOT_REQUESTED_NEW_COMPARISON_PLAN_REQUIRED")
    if (
        plan.execution_readiness == "BLOCKED"
        or plan.specification.compatibility.verdict.value != "FIT"
    ):
        raise ValueError("SIMULATION_CORE_OR_EXECUTION_PLAN_BLOCKED")
    evidence = baseline + adapted
    if not evidence:
        raise ValueError("SIMULATION_MEASUREMENTS_REQUIRED")
    if adapted:
        if adapted_specification is None:
            raise ValueError("SIMULATION_ADAPTED_CORE_SPECIFICATION_REQUIRED")
        adapted_specification = ContainerHarnessSpecification.model_validate_json(
            adapted_specification.model_dump_json()
        )
        if (
            adapted_specification.parent_harness_id != plan.specification.harness_id
            or adapted_specification.agent_id != plan.agent.agent_id
            or adapted_specification.target_id != plan.request.target.target_id
            or adapted_specification.agent_source_sha256 != plan.agent.source.content_sha256
            or adapted_specification.compatibility.verdict.value != "FIT"
            or adapted_specification.security != plan.specification.security
            or adapted_specification.mounts != plan.specification.mounts
            or adapted_specification.network != plan.specification.network
            or adapted_specification.source_files != plan.specification.source_files
            or adapted_specification.image != plan.specification.image
            or adapted_specification.installation != plan.specification.installation
        ):
            raise ValueError("SIMULATION_ADAPTED_CORE_OR_POLICY_CHANGED")
        candidate_request = ContainerHarnessRequest.model_validate(
            {
                **{
                    key: value
                    for key, value in adapted_specification.model_dump(mode="json").items()
                    if key in ContainerHarnessRequest.model_fields
                },
                "schema_version": "1.0",
            }
        )
        core = CompatibilityEngine().assess(plan.agent, plan.request.target)
        HarnessSpecificationGenerator().generate(
            plan.agent, plan.request.target, plan.request.host, core, candidate_request
        )
    for group, specification in ((baseline, plan.specification), (adapted, adapted_specification)):
        if group and any(
            r.benchmark.harness_sha256 != hashlib_specification(specification) for r in group
        ):
            raise ValueError("SIMULATION_BENCHMARK_HARNESS_CHANGED")
    for result in evidence:
        benchmark = result.benchmark
        if (
            benchmark.agent_id != plan.agent.agent_id
            or benchmark.agent_source_sha256 != plan.agent.source.content_sha256
            or benchmark.execution_evidence != EvidenceKind.MEASURED
            or result.runtime.image_id != plan.request.runtime.local_runtime.image_id
            or benchmark.conditions.simulation_fingerprints.get("simulation_world")
            != plan.world_sha256
            or benchmark.conditions.simulation_fingerprints.get("runtime_image")
            != plan.request.runtime.local_runtime.image_id.removeprefix("sha256:")
            or benchmark.conditions.simulation_fingerprints.get("simulation_input")
            != benchmark.conditions.input_sha256
            or result.plan.input_sha256 != plan.request.baseline.input_sha256
            or content_hash(benchmark.host.model_dump(mode="json"))
            != content_hash(plan.request.host.model_dump(mode="json"))
            or content_hash(benchmark.target.model_dump(mode="json"))
            != content_hash(plan.request.target.model_dump(mode="json"))
        ):
            raise ValueError("SIMULATION_BENCHMARK_INPUT_BINDING_CHANGED")
        if (
            not ExperimentEvaluator.complete(result)
            or result.runtime.limits_verified.value is not True
            or result.runtime.limits_verified.evidence != EvidenceKind.MEASURED
        ):
            raise ValueError("SIMULATION_BENCHMARK_RUNTIME_OR_CLEANUP_UNVERIFIED")
    outcome, comparison = ExperimentEvaluator(require_resource_evidence=True).compare(
        baseline, adapted, policy=plan.request.comparison_policy
    )
    collections = {c.run_id: c for c in state.collections}
    measured = [r for r in evidence if not r.benchmark.conditions.warmup]
    trace_ok = all(
        r.runtime.run_id in collections
        and collections[r.runtime.run_id].evidence == "MEASURED"
        and collections[r.runtime.run_id].runtime_outcome == "SUCCEEDED"
        and any(
            m.name == "queue_loss" and m.value == 0 for m in collections[r.runtime.run_id].metrics
        )
        and any(
            m.name == "processing_latency" and m.value is not None
            for m in collections[r.runtime.run_id].metrics
        )
        for r in measured
    )
    output_hashes = {
        collections[r.runtime.run_id].output_sha256
        for r in measured
        if r.runtime.run_id in collections
    }
    if outcome == "IMPROVED" and (not trace_ok or len(output_hashes) != 1):
        from adaptive_agent_harness.contracts.incubation import CandidateDecision

        comparison = comparison.model_copy(
            update={
                "decision": CandidateDecision.INCONCLUSIVE,
                "reasons": (
                    *comparison.reasons,
                    "AGENT_PROCESSING_COLLECTION_OR_OUTPUT_EQUIVALENCE_UNVERIFIED",
                ),
            }
        )
        outcome = "INCONCLUSIVE"
    status = (
        "MEASURED_IMPROVEMENT"
        if outcome == "IMPROVED"
        else "REJECTED"
        if outcome == "REGRESSED"
        else "HOLD"
    )
    event = SessionEvent(
        sequence=len(state.reports.audit) + 1,
        kind="RESPONSE",
        subject_sha256=content_hash(plan.model_dump(mode="json")),
        result_sha256=content_hash(comparison.model_dump(mode="json")),
    )
    observations = {r.run_id: r for r in state.observations}
    for record in evidence:
        previous = observations.get(record.benchmark.run_id)
        if previous is not None and previous != record.benchmark:
            raise ValueError("SIMULATION_MEASURED_RECORD_REWRITE_DENIED")
        observations[record.benchmark.run_id] = record.benchmark
    return SimulationIncubationState.model_validate(
        {
            **state.model_dump(mode="json"),
            "stage": "EVALUATED",
            "observations": [r.model_dump(mode="json") for r in observations.values()],
            "comparison": comparison.model_dump(mode="json"),
            "adaptation_status": status,
            "reports": SessionAudit(audit=(*state.reports.audit, event)).model_dump(mode="json"),
        }
    )


SIMULATION_COMMANDS = (
    "/agent",
    "/harness",
    "/maps",
    "/simulation",
    "/benchmark",
    "/adaptation",
    "/porting-status",
    "/history",
)


def simulation_deployment_manifest(state: SimulationIncubationState) -> dict[str, Any]:
    """A source/image-bound deployment review, never a hardware deployment grant."""
    plan, request = state.plan, state.plan.request
    return {
        "image_id": request.runtime.local_runtime.image_id,
        "manifest_digest": request.runtime.local_runtime.manifest_digest,
        "runtime_platform": "linux/amd64",
        "agent_source_sha256": plan.agent.source.content_sha256,
        "agent_files": plan.agent.source.file_hashes,
        "entrypoint": list(request.agent.argv),
        "world_sha256": plan.world_sha256,
        "world_files": [r.model_dump(mode="json") for r in plan.world.resources],
        "read_only_inputs": True,
        "ros_distro": request.runtime.ros_distro,
        "ros_topics": request.agent.input_topics,
        "required_sensors": [s.model_dump(mode="json") for s in plan.world.sensors],
        "dependencies": list(request.agent.dependencies),
        "resource_request": plan.specification.resource_limits.model_dump(mode="json"),
        "network": "none",
        "arm64_source_review": "POSSIBLE_REQUIRES_TOOLCHAIN_AND_DEPENDENCY_EVIDENCE"
        if request.agent.execution_kind in ("PYTHON", "ROS2")
        else "UNKNOWN_NATIVE_PORT_REQUIRED",
        "arm64_build": "UNKNOWN",
        "arm64_execution": "UNKNOWN",
        "gpu_npu_power_thermal_driver_sensor_characteristics": "UNKNOWN",
        "deployable": False,
        "hardware_control": False,
        "execution_authority": False,
    }


def simulation_view(state: SimulationIncubationState, command: str) -> dict[str, Any]:
    """A recorded projection for TUI and CLI, never a liveness query or dispatcher."""
    if command not in SIMULATION_COMMANDS:
        raise ValueError("SIMULATION_COMMAND_UNKNOWN")
    plan, request = state.plan, state.plan.request
    common = {
        "objective": state.objective,
        "recorded_stage": state.stage,
        "current_liveness": "UNKNOWN",
        "scope": "RECORDED_SIMULATION_INCUBATION",
        "execution_authority": False,
        "Phase6A": state.phase6a,
    }
    values = {
        "/agent": {
            "origin": request.agent.origin,
            "contract": request.agent.model_dump(mode="json"),
            "source_sha256": plan.agent.source.content_sha256,
            "compatibility": plan.specification.compatibility.verdict.value,
            "execution": "NOT_VERIFIED",
        },
        "/harness": {
            "preview": plan.specification.model_dump(mode="json"),
            "requested_resources": plan.specification.resource_limits.model_dump(mode="json"),
            "enforcement": plan.current_resource_enforcement,
        },
        "/maps": {
            "origin": request.world_kind,
            "world": plan.world.model_dump(mode="json"),
            "sha256": plan.world_sha256,
            "user_map_live": "NOT_VERIFIED",
        },
        "/simulation": {
            "readiness": plan.execution_readiness,
            "image_id": request.runtime.local_runtime.image_id,
            "new_live_runs": 0,
            "approval_needed": ["SESSION_OPEN", "EXECUTE_AGENT", "TERMINATE_AGENT"],
            "blockers": plan.blockers,
            "limitations": plan.limitations,
        },
        "/benchmark": {
            "processing_collections": [c.model_dump(mode="json") for c in state.collections],
            "observations": [r.model_dump(mode="json") for r in state.observations],
            "comparison": state.comparison.model_dump(mode="json") if state.comparison else None,
            "status": "NOT_RUN" if not state.observations else "RECORDED_MEASURED_COMPARISON",
        },
        "/adaptation": {
            "status": state.adaptation_status,
            "candidate_generation": "REQUIRES_MEASURED_BASELINE"
            if not state.observations
            else "EXISTING_CANDIDATE_PLANNER",
            "automatic_adoption": False,
        },
        "/porting-status": {
            "deployment_manifest": simulation_deployment_manifest(state),
            "connection_plan": plan.porting_plan.model_dump(mode="json"),
            "amd64": "PRIOR_RUNTIME_VERIFIED_NEW_AGENT_NOT_RUN",
            "arm64_build": "UNKNOWN",
            "arm64_execution": "UNKNOWN",
            "gpu_npu_power_thermal_sensors": "UNKNOWN",
        },
        "/history": {
            "events": [e.model_dump(mode="json") for e in state.reports.audit],
            "receipt_references": [request.phase13_report_path, request.acceptance_receipt_path],
            "integrity_scope": "LOCAL_SQLITE_CHAIN_NOT_SOC_AUTHENTICATION",
        },
    }
    if state.live_runs:
        from adaptive_agent_harness.orchestration.simulation_live import inspect_fixture_live

        live = [inspect_fixture_live(state, ref) for ref in state.live_runs]
        values["/agent"]["execution"] = "FIXTURE_LIVE_VALIDATED_USER_AGENT_NOT_RUN"
        values["/harness"]["enforcement"] = "VERIFIED_IN_RECORDED_RUNS"
        values["/harness"]["applied_limits"] = live[-1]["applied_limits"]
        values["/simulation"].update(
            new_live_runs=len(live),
            recorded_runs=live,
            approval_needed=[],
            session_status="RECORDED_RUNS_COMPLETE_NO_REMAINING_EXECUTION_AUTHORITY",
        )
        values["/benchmark"]["receiver_observations"] = live
        values["/benchmark"]["processing_benchmark_status"] = (
            "NOT_VERIFIED_PROCESSING_AND_FINAL_RESOURCES_MISSING"
        )
        values["/adaptation"]["missing_evidence"] = (
            "Fixed input, processing spans, final CPU and lifetime RSS+Swap"
        )
        values["/porting-status"]["amd64"] = "RECORDED_FIXTURE_LIVE_VERIFIED_USER_AGENT_NOT_RUN"
        values["/history"]["receipt_references"].extend(ref.receipt_path for ref in state.live_runs)
        common["live_evidence_scope"] = (
            "HASH_BOUND_HISTORICAL_FIXTURE_RECEIPTS_NOT_CURRENT_LIVENESS"
        )
    if state.benchmark_trial is not None:
        from adaptive_agent_harness.benchmark.simulation_paired import analyze_simulation_trial

        trial = state.benchmark_trial
        if trial.plan.capture_receipt_sha256 is not None and not any(
            ref.receipt_sha256 == trial.plan.capture_receipt_sha256 for ref in state.live_runs
        ):
            raise ValueError("SIMULATION_BENCHMARK_CAPTURE_REFERENCE_MISSING")
        for run in trial.runs:
            read_bound_json(Path(run.receipt_path), run.receipt_sha256)
        analysis = analyze_simulation_trial(trial)
        values["/benchmark"]["status"] = (
            "PREPARED_CAPTURE_REPLAY" if not trial.runs else analysis["status"]
        )
        values["/adaptation"]["status"] = (
            "MEASURED_IMPROVEMENT" if analysis["optimization_verified"] else "HOLD"
        )
        values["/adaptation"]["candidate_generation"] = "PREREGISTERED_RAM_BUDGET_ONLY"
        values["/benchmark"]["capture_replay_abba"] = analysis
        values["/benchmark"]["plan_sha256"] = trial.plan.digest
        values["/adaptation"]["capture_replay_abba"] = analysis
        values["/history"]["benchmark_plan_sha256"] = trial.plan.digest
        values["/history"]["receipt_references"].extend(run.receipt_path for run in trial.runs)
    return {**common, "data": values[command]}
