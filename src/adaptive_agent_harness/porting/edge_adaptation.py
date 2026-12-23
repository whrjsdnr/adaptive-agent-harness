"""Compose existing planning engines; never execute an Agent or grant access."""

import hashlib
import zipfile
from pathlib import Path

from packaging.utils import parse_wheel_filename

from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine
from adaptive_agent_harness.benchmark.paired import schedule
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.edge_adaptation import (
    EdgeAdaptationPlan,
    EdgePreparationRequest,
    FitAssessment,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits, TargetProfile
from adaptive_agent_harness.contracts.requirements import requirement_analysis_for
from adaptive_agent_harness.contracts.user_incubation import IncubationProject
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator
from adaptive_agent_harness.optimizer.planner import CandidatePlanner
from adaptive_agent_harness.porting.build_backends import verify_record_stream
from adaptive_agent_harness.porting.dependencies import EnvironmentDependencyResolver, inspect_wheel
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.oci_rootfs import FileInspection


def _read_pinned(item, limit):
    p = Path(item.path)
    raw, _ = read_regular(p.parent, p.name, limit, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != item.sha256:
        raise ValueError("EDGE_DEPENDENCY_ARTIFACT_CHANGED")
    return raw


def _native_wheel_snapshot(path, expected_sha256, architecture):
    """Reuse bounded ELF parser; static SONAME/NEEDED is never loader success."""
    result = {}
    machine = {"x86_64": 62, "aarch64": 183, "arm64": 183, "AMD64": 62}[architecture]
    with regular_file(path.parent, path.name) as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != expected_sha256:
            raise ValueError("EDGE_DEPENDENCY_ARTIFACT_CHANGED")
        source.seek(0)
        with zipfile.ZipFile(source) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                with archive.open(info) as body:
                    prefix = body.read(64)
                    if not prefix.startswith(b"\x7fELF"):
                        if ".so" in Path(info.filename).name or Path(info.filename).suffix in {
                            ".pyd",
                            ".dll",
                        }:
                            result[path.name + ":" + info.filename] = {
                                "status": "UNKNOWN_NATIVE_FILE_FORMAT"
                            }
                        continue
                    inspection = FileInspection()
                    inspection.consume(prefix)
                    while raw := body.read(1024**2):
                        inspection.consume(raw)
                observation = inspection.result()
                if observation.get("elf", {}).get("machine") not in (None, machine):
                    raise ValueError("EDGE_NATIVE_ARCHITECTURE_MISMATCH")
                result[path.name + ":" + info.filename] = observation
        source.seek(0)
        if hashlib.file_digest(source, "sha256").hexdigest() != expected_sha256:
            raise ValueError("EDGE_DEPENDENCY_ARTIFACT_CHANGED")
    return result


def edge_input_hash(state: IncubationProject) -> str:
    return content_hash(
        {
            name: getattr(state, name).model_dump(mode="json")
            if hasattr(getattr(state, name), "model_dump")
            else getattr(state, name)
            for name in ("agent", "hardware", "data_profile", "data_bindings")
        }
        | {
            "sensor_requirements": [r.model_dump(mode="json") for r in state.sensor_requirements]
            if state.sensor_requirements is not None
            else None
        }
    )


def prepare_edge_plan(
    state: IncubationProject, request: EdgePreparationRequest
) -> EdgeAdaptationPlan:
    """Immutable source/target snapshots; declared capacities never attest hardware."""
    from adaptive_agent_harness.orchestration.user_incubation import verify_agent

    state = IncubationProject.model_validate_json(state.model_dump_json())
    request = EdgePreparationRequest.model_validate_json(request.model_dump_json())
    if state.agent is None or state.hardware is None:
        raise ValueError("EDGE_AGENT_AND_HARDWARE_REQUIRED")
    verify_agent(state.agent)
    agent = state.agent.analysis
    hardware = state.hardware
    target = hardware.target
    capacity = target.hardware.resources
    # This registration format explicitly has no device attestation. Preserve
    # supplied capacities as declarations, while labelling the plan simulation.
    if target.kind != "RESOURCE_SIMULATION" and (
        capacity.cpu_cores.value is not None and capacity.ram_bytes.value is not None
    ):
        target = TargetProfile.model_validate(
            {
                **target.model_dump(),
                "kind": "RESOURCE_SIMULATION",
                "simulated_limits": ResourceLimits(
                    cpu_cores=float(capacity.cpu_cores.value), ram_bytes=capacity.ram_bytes.value
                ),
            }
        )
        hardware = type(hardware).model_validate({**hardware.model_dump(), "target": target})
    engine = CompatibilityEngine()
    plan = HarnessSpecificationGenerator().plan_hardware(agent, target)
    connections = PortingManager().plan_connections(agent, target, plan)
    adaptation = CandidatePlanner().plan_static_adaptation(agent, target, plan)
    report = engine.assess(agent, target)

    def group(areas):
        rows = [c for c in report.checks if c.area.split(":")[0] in areas]
        verdict = next(
            (
                v
                for v in ("UNSUPPORTED", "UNKNOWN", "ADAPT_REQUIRED", "FIT")
                if any(c.verdict == v for c in rows)
            ),
            "UNKNOWN",
        )
        return FitAssessment(
            verdict="INCOMPATIBLE" if verdict == "UNSUPPORTED" else verdict,
            reasons=tuple(c.reason for c in rows) or ("No evidence for this dimension",),
        )

    data = None
    if state.sensor_requirements is not None and state.data_profile is not None:
        if state.data_profile.hardware_sha256 not in (
            None,
            content_hash(state.hardware.target.model_dump(mode="json")),
        ):
            raise ValueError("EDGE_SENSOR_HARDWARE_BINDING_MISMATCH")
        data = engine.assess_data(
            agent.source.content_sha256,
            state.sensor_requirements,
            state.data_profile,
            state.data_bindings or {},
        )
    dimensions = {
        "CORE_FIT": group({"os", "architecture", "gpu", "cuda"}),
        "RESOURCE_FIT": group({"cpu_capacity", "ram_capacity"}),
        "RUNTIME_FIT": group({"python_runtime", "deployment", "docker_cli", "docker_access"}),
        "DATA_FIT": FitAssessment(
            verdict={"DIRECT": "FIT", "ADAPTABLE": "ADAPT_REQUIRED"}.get(data.verdict, data.verdict)
            if data
            else "UNKNOWN",
            reasons=(
                "Existing sensor engine comparison; actual receipt is separate"
                if data
                else "Input inventory/schema not explicitly bound",
            ),
        ),
    }
    if dimensions["RESOURCE_FIT"].verdict != "INCOMPATIBLE":
        dimensions["RESOURCE_FIT"] = FitAssessment(
            verdict="UNKNOWN",
            reasons=(
                *dimensions["RESOURCE_FIT"].reasons,
                "Minimum storage/power and measured resource sufficiency are UNKNOWN; CPU/RAM subchecks remain in hardware_plan",
            ),
        )
    npu = state.agent.npu_requirement
    if npu.value is not None:
        current = dimensions["CORE_FIT"]
        verdict = (
            "UNKNOWN"
            if hardware.npu.value is None
            else "FIT"
            if npu.value == hardware.npu.value
            else "INCOMPATIBLE"
        )
        if current.verdict != "INCOMPATIBLE":
            verdict = next(
                v
                for v in ("INCOMPATIBLE", "UNKNOWN", "ADAPT_REQUIRED", "FIT")
                if v in (current.verdict, verdict)
            )
        else:
            verdict = "INCOMPATIBLE"
        dimensions["CORE_FIT"] = FitAssessment(
            verdict=verdict,
            reasons=(
                *current.reasons,
                "NPU requirement compared as a declaration; driver/runtime unverified",
            ),
        )
    if state.agent.kind == "ROS2" or state.agent.ros_distribution.value is not None:
        current = dimensions["RUNTIME_FIT"]
        required = state.agent.ros_distribution.value
        verdict = (
            "UNKNOWN"
            if required is None or hardware.ros_distribution.value is None
            else "FIT"
            if required == hardware.ros_distribution.value
            else "INCOMPATIBLE"
        )
        verdict = next(
            v
            for v in ("INCOMPATIBLE", "UNKNOWN", "ADAPT_REQUIRED", "FIT")
            if v in (current.verdict, verdict)
        )
        dimensions["RUNTIME_FIT"] = FitAssessment(
            verdict=verdict,
            reasons=(
                *current.reasons,
                "ROS distribution declaration comparison; DDS/communication require runtime evidence",
            ),
        )
    resolution = None
    context = request.context
    input_hashes = {}
    native_artifacts = {}
    if request.locks or request.wheels:
        if context is None:
            raise ValueError("EDGE_EXPLICIT_DEPENDENCY_CONTEXT_REQUIRED")
    if context:
        arch = {"arm64": "aarch64", "amd64": "x86_64", "AMD64": "x86_64"}
        target_arch = target.hardware.platform.architecture.value
        if target_arch is None or arch.get(context.architecture, context.architecture) != arch.get(
            target_arch, target_arch
        ):
            raise ValueError("EDGE_DEPENDENCY_TARGET_ARCHITECTURE_MISMATCH")
        versions = [
            r.version.value
            for r in target.runtimes
            if r.name.lower() == "python" and r.available.value is True
        ]
        if context.python_version not in versions:
            raise ValueError("EDGE_DEPENDENCY_PYTHON_TARGET_MISMATCH")
        target_os = target.hardware.platform.os.value
        target_os = (
            {"win32": "win32", "windows": "win32", "macos": "darwin"}.get(
                target_os.lower(), target_os.lower()
            )
            if target_os
            else None
        )
        if context.sys_platform != target_os:
            raise ValueError("EDGE_DEPENDENCY_OS_TARGET_MISMATCH")
        locks = tuple(_read_pinned(item, 16 * 1024**2) for item in request.locks)
        wheels = []
        for item in request.wheels:
            _read_pinned(item, 256 * 1024**2)
            path = Path(item.path)
            # These are third-party dependencies. The optional agent argument
            # instead verifies an Agent's own built Wheel source inventory.
            wheel = inspect_wheel(path.parent, path.name)
            if wheel.artifact.sha256 != item.sha256:
                raise ValueError("EDGE_DEPENDENCY_ARTIFACT_CHANGED")
            verify_record_stream(path.parent, wheel.artifact, expanded_limit=512 * 1024**2)
            native_artifacts.update(_native_wheel_snapshot(path, item.sha256, context.architecture))
            wheels.append(wheel)
        input_hashes = {item.path: item.sha256 for item in (*request.locks, *request.wheels)}
        resolution = EnvironmentDependencyResolver().resolve(
            agent,
            locks=locks,
            python_version=context.python_version,
            compatible_tags=context.compatible_tags,
            local_wheels=tuple(wheels),
        )
    complete = resolution is not None and not resolution.missing and not resolution.unknowns
    pure = (
        complete
        and bool(resolution.wheels)
        and not native_artifacts
        and all(
            all(
                t.platform == "any" and t.abi == "none" for t in parse_wheel_filename(w.filename)[3]
            )
            for w in resolution.wheels
        )
    )
    dimensions["ABI_FIT"] = FitAssessment(
        verdict="FIT" if pure else "UNKNOWN",
        reasons=(
            "Closed pure-Python Wheel tags statically compatible; import not executed"
            if pure
            else "Native ELF/GLIBC/libstdc++/loader or dependency closure unverified",
        ),
    )
    dimensions["PORTABILITY_FIT"] = FitAssessment(
        verdict="FIT" if complete else "UNKNOWN",
        reasons=(
            "Existing locked resolver satisfied the exact target tag context; no device proof"
            if complete
            else "Target-specific hashed dependency closure required",
        ),
    )
    vm = agent.requirements.execution_mode.value == "VM"
    if request.os_kernel_required is not None:
        if hardware.kernel.value is None:
            current = dimensions["RUNTIME_FIT"]
            dimensions["RUNTIME_FIT"] = FitAssessment(
                verdict="INCOMPATIBLE" if current.verdict == "INCOMPATIBLE" else "UNKNOWN",
                reasons=(
                    *current.reasons,
                    "Target kernel UNKNOWN; cannot establish whether a VM is needed",
                ),
            )
        elif request.os_kernel_required != hardware.kernel.value:
            vm = True
    incompatible = any(v.verdict == "INCOMPATIBLE" for v in dimensions.values())
    generation = (
        "BLOCKED"
        if incompatible
        else "VM_REQUIRED_PLAN_ONLY"
        if vm
        else (
            "STATIC_READY"
            if all(v.verdict == "FIT" for v in dimensions.values())
            else "REVIEW_ONLY"
        )
    )
    orders = schedule(request.benchmark_blocks)
    benchmark = {
        "status": "NOT_EXECUTED",
        "engine": "benchmark.paired + benchmark.simulation_paired",
        "schedule": [{"arm": a, "block": b, "warmup": w} for a, b, w in orders],
        "bootstrap_unit": "WHOLE_ABBA_BLOCK",
        "minimum_replay_runs": len(orders),
        "proposed_live_limit": request.max_live,
        "budget_fit": len(orders) <= request.max_live,
        "blockers": [
            "Fixed input Artifact bytes and exact runtime/commands not yet bound",
            "Minimum22 replay operations exceed proposed20 Live operations",
        ]
        if len(orders) > request.max_live
        else ["Fixed input Artifact bytes and exact runtime/commands not yet bound"],
        "metrics": dict.fromkeys(
            (
                "final_cpu_seconds",
                "lifetime_rss_swap_bytes",
                "latency_p50_seconds",
                "latency_p95_seconds",
                "throughput",
                "queue_drops",
                "storage_bytes",
                "oom",
                "timeout",
                "output_consistency",
            )
        ),
        "optimization_verified": False,
        "automatic_adoption": False,
    }
    verify_agent(state.agent)
    return EdgeAdaptationPlan(
        agent=state.agent,
        hardware=hardware,
        requirements=requirement_analysis_for(agent),
        requirement_manifest={
            "source_sha256": agent.source.content_sha256,
            "evidence": "STATIC_DECLARED_OR_UNKNOWN_NOT_RUNTIME_PROOF",
            "operational": agent.requirements.model_dump(mode="json"),
            "direct_dependencies": [d.model_dump(mode="json") for d in agent.dependencies],
            "resolved_artifacts": [w.model_dump(mode="json") for w in resolution.wheels]
            if resolution
            else None,
            "transitive_closure_status": "STATIC_RESOLVED" if complete else "UNKNOWN",
            "sensor_requirements": [r.model_dump(mode="json") for r in state.sensor_requirements]
            if state.sensor_requirements is not None
            else None,
            "input_transport": state.agent.input_transport,
            "output_transport": state.agent.output_transport,
            "input_schema": state.agent.input_schema.model_dump(mode="json")
            if state.agent.input_schema
            else None,
            "output_schema": state.agent.output_schema.model_dump(mode="json")
            if state.agent.output_schema
            else None,
            "entrypoint": state.agent.entrypoint,
            "argv": list(state.agent.argv),
            "native_library_closure": None,
            "minimum_storage_bytes": None,
            "network_required": state.agent.network_required.model_dump(mode="json"),
        },
        hardware_plan=plan,
        connections=connections,
        adaptation=adaptation,
        data=data,
        dependencies=resolution,
        dependency_input_hashes=input_hashes,
        native_artifacts=native_artifacts,
        dimensions=dimensions,
        generation=generation,
        input_sha256=edge_input_hash(state),
        benchmark=benchmark,
        porting={
            "target_architecture": target.hardware.platform.architecture.value,
            "static_compatibility": {k: v.verdict for k, v in dimensions.items()},
            "emulated_runtime": "NOT_EXECUTED",
            "real_device": "NOT_VERIFIED",
            "arm64_porting_ready": False,
            "vm_implementation": "NOT_IMPLEMENTED_PLAN_ONLY",
            "container_image_plan": {
                "platform": target.hardware.platform.architecture.value,
                "base_reference": state.agent.image.reference,
                "build_executed": False,
            },
            "deployment": "BLOCKED_UNTIL_TARGET_RUNTIME_AND_SENSOR_VALIDATION",
            "rollback": {
                "original_source_sha256": agent.source.content_sha256,
                "previous_device_image_digest": None,
                "device_rollback_verified": False,
            },
            "emulation_plan": "If separately approved: pinned ARM64 runtime/QEMU artifacts, bounded namespace and resources; no device performance claim",
        },
    )
