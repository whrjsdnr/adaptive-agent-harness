"""User-facing composition of existing onboarding, packaging, maps and SQLite."""

import hashlib
import re
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree as ET

from adaptive_agent_harness.analyzer import AgentAnalyzer
from adaptive_agent_harness.contracts.base import Fact, content_hash, known
from adaptive_agent_harness.contracts.harness import (
    ContainerHarnessRequest,
    DependencyInstallation,
    SecuritySettings,
)
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.operating import PortableHarnessManifest
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement
from adaptive_agent_harness.contracts.user_incubation import (
    AgentRegistration,
    AgentRegistrationInput,
    HardwareRegistration,
    IncubationProject,
)
from adaptive_agent_harness.contracts.vision_input import (
    ImageFileResultContract,
    VisionFilePolicy,
    VisionInputEvidence,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.orchestration.bootstrap import local_profile
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.onboarding import validate_source_directory, verify_onboarding
from adaptive_agent_harness.porting.user_world import inspect_user_world
from adaptive_agent_harness.storage.baseline import publish_private_json
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

COMMANDS = (
    "/project",
    "/agent",
    "/hardware",
    "/harness",
    "/maps",
    "/simulation",
    "/benchmark",
    "/adaptation",
    "/porting-status",
    "/history",
)


def _event(state, kind, subject, *, artifact=None):
    event = SessionEvent(
        sequence=len(state.reports.audit) + 1,
        kind=kind,
        subject_sha256=content_hash(subject),
        artifact_reference=artifact,
    )
    return state.model_copy(update={"reports": SessionAudit(audit=(*state.reports.audit, event))})


def create_project(project: Path, output: Path, objective: str) -> Path:
    project, output = project.absolute(), output.absolute()
    for path in (project, output):
        if ".." in path.parts:
            raise ValueError("INCUBATION_NORMALIZED_PATH_REQUIRED")
        no_symlink_ancestors(path)
    if not project.is_dir() or not output.is_relative_to(project / "artifacts"):
        raise ValueError("INCUBATION_PRIVATE_ARTIFACT_WORKSPACE_REQUIRED")
    output.mkdir(mode=0o700, parents=True)
    state = IncubationProject(
        project_root=str(project), workspace_root=str(output), objective=objective
    )
    state = _event(state, "OPEN", {"objective": objective, "workspace": str(output)})
    path = output / "state.sqlite"
    with SQLiteHarnessStateStore(path) as store:
        store.save(state, operation="CHECKPOINT")
    return path


def load_project(path: Path) -> IncubationProject:
    with SQLiteHarnessStateStore(path.absolute(), read_only=True) as store:
        state = store.load()
    if not isinstance(state, IncubationProject):
        raise ValueError("USER_INCUBATION_CHECKPOINT_REQUIRED")
    root = Path(state.workspace_root)
    if path.absolute() != root / "state.sqlite":
        raise ValueError("INCUBATION_WORKSPACE_RELOCATED")
    for name, digest in state.artifacts.items():
        raw, _ = read_regular(root, name, 16 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("INCUBATION_ARTIFACT_CHANGED")
    return state


def _artifact(state, name, value):
    path = Path(state.workspace_root) / name
    publish_private_json(path, value)
    return state.model_copy(
        update={
            "artifacts": {
                **state.artifacts,
                name: hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        }
    )


def _mutate(path: Path, operation, callback):
    # Hold the existing exclusive writer through validation, export and checkpoint.
    load_project(path)
    with SQLiteHarnessStateStore(path.absolute()) as store:
        state = store.load()
        if not isinstance(state, IncubationProject):
            raise ValueError("USER_INCUBATION_CHECKPOINT_REQUIRED")
        try:
            updated = callback(state)
            receipt_name = "receipt-" + str(uuid4()) + ".json"
            updated = _artifact(
                updated,
                receipt_name,
                {
                    "operation": operation,
                    "result_sha256": content_hash(updated.model_dump(mode="json")),
                    "verification": "STATIC_PREPARATION_ONLY",
                    "execution_authority": False,
                },
            )
            updated = _event(
                updated,
                "RESPONSE",
                {"operation": operation},
                artifact=str(Path(state.workspace_root) / receipt_name),
            )
            store.save(updated, operation="CHECKPOINT")
            return updated
        except (OSError, ValueError, RuntimeError) as error:
            # First failure is retained without source/secret contents or auto retries.
            code = getattr(error, "code", str(error))
            failure = {
                "operation": operation,
                "type": type(error).__name__,
                "code": code if re.fullmatch(r"[A-Z0-9_]{1,100}", code) else type(error).__name__,
            }
            name = "failure-" + str(uuid4()) + ".json"
            try:
                failed = _artifact(state, name, failure)
            except (OSError, ValueError, RuntimeError) as secondary:
                failed = state
                failure["failure_receipt_error"] = type(secondary).__name__
                name = None
            failed = _event(
                failed,
                "ERROR",
                failure,
                artifact=str(Path(state.workspace_root) / name) if name else None,
            )
            store.save(failed, operation="CHECKPOINT")
            raise


def verify_agent(agent: AgentRegistration):
    source = Path(agent.source_root)
    no_symlink_ancestors(source)
    exclusions = agent.analysis.source.excluded_directories
    validate_source_directory(source, excluded_directories=exclusions)
    current = AgentAnalyzer(excluded_directories=exclusions).analyze(
        source,
        agent_id=agent.analysis.agent_id,
        operational_requirements=agent.analysis.requirements,
        include_requirement_analysis=True,
    )
    if current.source.file_hashes != agent.analysis.source.file_hashes:
        raise ValueError("ONBOARDING_SOURCE_CHANGED")
    for name, digest in agent.supplemental_files.items():
        raw, _ = read_regular(source, name, 2_000_000, reject_hardlinks=True)
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("ONBOARDING_SOURCE_CHANGED")
    return current


def register_agent(path: Path, request: AgentRegistrationInput):
    request = AgentRegistrationInput.model_validate_json(request.model_dump_json())

    def apply(state):
        if state.agent is not None:
            raise ValueError("AGENT_ALREADY_REGISTERED_CREATE_NEW_PROJECT")
        source, workspace = Path(request.source_root).absolute(), Path(state.workspace_root)
        if ".." in source.parts:
            raise ValueError("INCUBATION_NORMALIZED_PATH_REQUIRED")
        no_symlink_ancestors(source)
        if any(
            part in AgentAnalyzer.EXCLUDED or part.startswith(".env")
            for part in Path(request.entrypoint).parts
        ):
            raise ValueError("ONBOARDING_EXCLUDED_ENTRYPOINT")
        if source.is_relative_to(workspace) or workspace.is_relative_to(source):
            raise ValueError("ONBOARDING_OUTPUT_SOURCE_OVERLAP")
        if (
            source.is_relative_to(Path(state.project_root) / "tests/fixtures")
            and request.origin != "FIXTURE"
        ):
            raise ValueError("REPOSITORY_FIXTURE_CANNOT_BECOME_USER_AGENT")
        analyzer = AgentAnalyzer(excluded_directories=request.excluded_directories)
        if any(part in analyzer.excluded for part in Path(request.entrypoint).parts):
            raise ValueError("ONBOARDING_EXCLUDED_ENTRYPOINT")
        validate_source_directory(source, excluded_directories=request.excluded_directories)
        analysis = analyzer.analyze(
            source,
            operational_requirements=request.requirements,
            include_requirement_analysis=True,
        )
        supplemental, metadata = {}, []
        for name in request.resource_files:
            if any(
                part in analyzer.excluded or part.startswith(".env") for part in Path(name).parts
            ):
                raise ValueError("ONBOARDING_EXCLUDED_RESOURCE")
        for name in dict.fromkeys(
            (request.entrypoint, "package.xml", "Dockerfile", "uv.lock", *request.resource_files)
        ):
            if (
                name != request.entrypoint
                and name not in request.resource_files
                and not (source / name).exists()
            ):
                continue
            raw, _ = read_regular(source, name, 2_000_000, reject_hardlinks=True)
            supplemental[name] = hashlib.sha256(raw).hexdigest()
            if name == "package.xml":
                if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                    raise ValueError("ROS_PACKAGE_EXTERNAL_ENTITY_FORBIDDEN")
                xml = ET.fromstring(raw)
                metadata.extend(e.text.strip() for e in xml if e.tag.endswith("depend") and e.text)
                if len(metadata) > 256 or any(
                    not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,127}", item) for item in metadata
                ):
                    raise ValueError("ROS_DEPENDENCY_METADATA_INVALID")
        data = request.model_dump(
            exclude={"requirements", "resource_files", "excluded_directories"}
        )
        data["source_root"] = str(source)
        agent = AgentRegistration(
            **data,
            analysis=analysis,
            supplemental_files=supplemental,
            dependency_metadata=tuple(metadata),
        )
        verify_agent(agent)
        return _artifact(
            state.model_copy(update={"agent": agent}),
            "agent-manifest.json",
            agent.model_dump(mode="json"),
        )

    return _mutate(path, "REGISTER_AGENT", apply)


def register_hardware(path: Path, hardware: HardwareRegistration):
    hardware = HardwareRegistration.model_validate_json(hardware.model_dump_json())

    def apply(state):
        if state.hardware is not None:
            raise ValueError("HARDWARE_ALREADY_REGISTERED_CREATE_NEW_PROJECT")
        return _artifact(
            state.model_copy(update={"hardware": hardware}),
            "hardware-profile.json",
            hardware.model_dump(mode="json"),
        )

    return _mutate(path, "REGISTER_HARDWARE", apply)


def generate_harness(
    path: Path, *, cpu: float, ram_bytes: int, host=None, runtime_state: Path | None = None
):
    current = load_project(path)
    if current.adaptation_plan_path:
        edge = load_adaptation_plan(current)
        if edge.generation in {"BLOCKED", "VM_REQUIRED_PLAN_ONLY"}:
            raise ValueError("EDGE_COMPATIBILITY_HARNESS_BLOCKED")
    if current.data_compatibility and current.data_compatibility.verdict == "INCOMPATIBLE":
        raise ValueError("DATA_FIT_INCOMPATIBLE_HARNESS_BLOCKED")
    if runtime_state is not None:
        if cpu != 2 or ram_bytes != 3 * 1024**3:
            raise ValueError("STANDALONE_SHARED_SIMULATION_BUDGET_REQUIRED")
        from adaptive_agent_harness.porting.standalone import generate_standalone

        return generate_standalone(path, runtime_state, host=host)

    def apply(state):
        if not 0 < cpu <= 2 or not 0 < ram_bytes <= 3 * 1024**3:
            raise ValueError("PERSONAL_DEV_TEST_RESOURCE_CEILING_EXCEEDED")
        if state.agent is None or state.hardware is None or state.harness is not None:
            raise ValueError("REGISTER_AGENT_AND_HARDWARE_BEFORE_NEW_HARNESS")
        agent = state.agent
        verify_agent(agent)
        request = ContainerHarnessRequest(
            image=agent.image,
            argv=agent.argv,
            resource_limits=ResourceLimits(cpu_cores=cpu, ram_bytes=ram_bytes),
            network_required=agent.network_required,
            source_files=agent.analysis.source.file_hashes | agent.supplemental_files,
            source_complete=agent.source_complete,
            working_directory=agent.working_directory or Fact(),
            installation=DependencyInstallation(
                mode="PREINSTALLED"
                if agent.analysis.dependencies or agent.dependency_metadata
                else "NONE"
            ),
            security=SecuritySettings(
                user_id=65532,
                group_id=65532,
                pids_limit=128,
                read_only_rootfs_compatible=known(
                    True, "Requested isolated trial; actual compatibility untested"
                ),
            ),
        )
        package_root = Path(state.workspace_root) / "packages"
        no_symlink_ancestors(package_root)
        package_root.mkdir(mode=0o700, exist_ok=True)
        record = PortingManager().onboard_agent(
            Path(agent.source_root),
            host=host or local_profile(),
            target=state.hardware.target,
            request=request,
            requirements=agent.analysis.requirements,
            output_root=package_root,
            agent_id=agent.analysis.agent_id,
            source_exclusions=agent.analysis.source.excluded_directories,
        )
        verify_agent(agent)
        if record.agent.source.file_hashes != agent.analysis.source.file_hashes:
            raise ValueError("ONBOARDING_SOURCE_CHANGED")
        state = _artifact(
            state.model_copy(update={"harness": record}),
            "harness-binding.json",
            record.model_dump(mode="json"),
        )
        return _artifact(
            state,
            "runtime-contract.json",
            {
                "argv": agent.argv,
                "source_sha256": agent.analysis.source.content_sha256,
                "supplemental_files": agent.supplemental_files,
                "health": agent.health.model_dump(mode="json"),
                "shutdown": agent.shutdown.model_dump(mode="json"),
                "logging": "Runner stdout/stderr capture; receipt required",
                "stop_cleanup": "Existing Managed/DEV_TEST Runner ownership, process drain and cleanup gates",
                "input_topics": agent.input_topics,
                "input_transport": agent.input_transport,
                "output_transport": agent.output_transport,
                "working_directory": record.specification.working_directory.model_dump(mode="json"),
                "input_schema": agent.input_schema.model_dump(mode="json")
                if agent.input_schema
                else None,
                "output_schema": agent.output_schema.model_dump(mode="json")
                if agent.output_schema
                else None,
                "adapter_status": "PROTOCOL_REVIEW_REQUIRED",
                "core_fit": core_fit(state),
                "sensor_binding": state.data_compatibility.model_dump(mode="json")
                if state.data_compatibility
                else None,
                "health_probe_verified": False,
                "resources_enforced": False,
                "execution_authority": False,
            },
        )

    return _mutate(path, "GENERATE_HARNESS", apply)


def bind_user_map(path: Path, selected_world: str, capabilities):
    def apply(state):
        if state.world is not None or state.simulation_state_path:
            raise ValueError("WORLD_ALREADY_BOUND_CREATE_NEW_PROJECT")
        world = inspect_user_world(Path(state.project_root), selected_world, capabilities)
        return _artifact(
            state.model_copy(update={"world": world, "world_origin": "USER"}),
            "map-binding.json",
            world.model_dump(mode="json"),
        )

    return _mutate(path, "BIND_USER_MAP", apply)


def prepare_simulation(path: Path, template_state: Path):
    """Reuse a qualified runtime request; user inputs replace only reviewed bindings."""
    existing = load_project(path)
    if "standalone-generation.json" in existing.artifacts:
        from adaptive_agent_harness.orchestration.simulation_incubation import inspect_simulation

        if (
            inspect_simulation(template_state.absolute()).plan.request.runtime
            != inspect_simulation(Path(existing.simulation_state_path)).plan.request.runtime
        ):
            raise ValueError("STANDALONE_RUNTIME_REBIND_DENIED")
        verify_onboarding(PortingManager(), existing.harness)
        return existing
    from adaptive_agent_harness.contracts.simulation_incubation import SimulationAgentContract
    from adaptive_agent_harness.orchestration.simulation_incubation import (
        checkpoint_simulation,
        inspect_simulation,
        prepare_simulation_incubation,
    )
    from adaptive_agent_harness.porting.simulation_incubation import (
        prepare_incubation_execution_review,
    )

    def apply(state):
        if state.agent is None or state.harness is None or state.simulation_state_path:
            raise ValueError("GENERATE_HARNESS_BEFORE_NEW_SIMULATION")
        verify_agent(state.agent)
        verify_onboarding(PortingManager(), state.harness)
        a = state.agent
        if any(r.kind != "TELEMETRY" for r in (state.sensor_requirements or ())):
            raise ValueError("SENSOR_RUNTIME_BINDING_NOT_VERIFIED")
        if state.data_compatibility and state.data_compatibility.verdict != "DIRECT":
            raise ValueError("DATA_FIT_OR_SENSOR_RUNTIME_BINDING_NOT_READY")
        if a.input_transport == "FILE_CLI" or a.output_transport in {
            "FILES",
            "JSON_DOCUMENT_STDOUT",
        }:
            raise ValueError("SIMULATION_IO_TRANSPORT_ADAPTER_REQUIRED")
        template = inspect_simulation(template_state.absolute()).plan.request
        if a.kind == "CONTAINER" or not a.input_topics or a.output_schema is None:
            raise ValueError("SIMULATION_PROTOCOL_CONTRACT_REQUIRED")
        if a.network_required.value is not False:
            raise ValueError("READONLY_SIMULATION_NETWORK_DENIAL_CONTRACT_REQUIRED")
        agent = SimulationAgentContract(
            origin=a.origin,
            source_root=a.source_root,
            entrypoint=a.entrypoint,
            execution_kind=a.kind,
            argv=a.argv,
            input_topics=a.input_topics,
            input_transport=a.input_transport
            or ("ROS2_READ_ONLY" if a.kind == "ROS2" else "JSONL_STDIN"),
            output_schema=a.output_schema,
            requirements=a.analysis.requirements,
            dependencies=tuple(d.name + d.specifier for d in a.analysis.dependencies)
            + a.dependency_metadata,
            health_contract=a.health.value or "UNKNOWN",
            shutdown_contract=a.shutdown.value or "UNKNOWN",
        )
        # Never substitute a user map with a default after explicit selection.
        changes = {}
        if state.world_origin == "USER":
            changes = {
                "world_kind": "USER",
                "selected_world": state.world.selected_world,
                "world_resource_root": str(Path(state.project_root) / "maps"),
            }
        request = template.model_copy(
            update={
                "project_root": state.project_root,
                "objective": state.objective,
                "agent": agent,
                "host": state.harness.host,
                "target": state.hardware.target,
                "harness_request": ContainerHarnessRequest.model_validate(
                    {
                        **template.harness_request.model_dump(),
                        "argv": a.argv,
                        "image": a.image,
                        "resource_limits": state.harness.specification.resource_limits,
                    }
                ),
                "baseline": template.baseline.model_copy(
                    update={
                        "warmups": 0,
                        "repetitions": 1,
                        "input_sha256": content_hash(
                            {
                                "agent": a.model_dump(mode="json"),
                                "world": changes or template.selected_world,
                            }
                        ),
                    }
                ),
                "benchmark_requested": False,
                **changes,
            }
        )
        simulation = prepare_simulation_incubation(request)
        output = Path(state.workspace_root) / "simulation"
        output.mkdir(mode=0o700)
        checkpoint_simulation(simulation, output / "state.sqlite")
        review = prepare_incubation_execution_review(
            simulation, output / "execution-approval-request.json"
        )
        state = state.model_copy(
            update={
                "simulation_state_path": str(output / "state.sqlite"),
                "simulation_review_path": str(output / "execution-approval-request.json"),
                "world": simulation.plan.world,
                "world_origin": request.world_kind,
            }
        )
        return _artifact(
            state,
            "simulation-binding.json",
            {
                "state_path": state.simulation_state_path,
                "review_path": state.simulation_review_path,
                "review_sha256": hashlib.sha256(
                    Path(state.simulation_review_path).read_bytes()
                ).hexdigest(),
                "runtime_image": request.runtime.local_runtime.image_id,
                "status": review["status"],
                "actual_runs": 0,
                "execution_authority": False,
                "generated_harness_sha256": state.harness.context.harness_specification_sha256,
                "simulation_harness_sha256": content_hash(
                    simulation.plan.specification.model_dump(mode="json")
                ),
                "same_harness_executed": False,
            },
        )

    return _mutate(path, "PREPARE_SIMULATION", apply)


def export_porting(path: Path):
    def apply(state):
        if state.harness is None or state.porting_manifest_path:
            raise ValueError("GENERATE_HARNESS_BEFORE_NEW_PORTING_PACKAGE")
        record = state.harness
        verify_agent(state.agent)
        verify_onboarding(PortingManager(), record)
        req = record.agent.requirements
        portable = PortableHarnessManifest(
            source_sha256=record.context.source_sha256,
            specification_sha256=record.context.harness_specification_sha256,
            dependency_manifest_sha256=record.environment.dependencies_sha256,
            python_requirement=req.python_specifier.value,
            os_requirement=req.os.value,
            architecture_requirement=req.architecture.value,
            resource_cpu=record.specification.resource_limits.cpu_cores,
            resource_ram_bytes=record.specification.resource_limits.ram_bytes,
            connection_plan_sha256=record.context.connection_plan_sha256,
        )
        hardware = state.hardware
        state = _artifact(state, "portable-harness.json", portable.model_dump(mode="json"))
        manifest = {
            "portable_manifest": portable.model_dump(mode="json"),
            "package_directory": record.package_directory,
            "package_sha256": record.context.package_sha256,
            "image_reference": record.specification.image.reference,
            "platform": record.specification.container_platform.model_dump(mode="json"),
            "target": hardware.model_dump(mode="json"),
            "dependencies": [d.model_dump(mode="json") for d in record.agent.dependencies],
            "health": state.agent.health.model_dump(mode="json"),
            "shutdown": state.agent.shutdown.model_dump(mode="json"),
            "rollback": "Stop/remove only owned trial; retain original Agent, image and prior package; reapprove previous manifest on destination",
            "readiness": "STATIC_PACKAGE_PREPARED_REVALIDATE_DESTINATION",
            "image_built": False,
            "device_execution_verified": False,
            "arm64_build_verified": False,
            "arm64_execution_verified": False,
            "sensor_gpu_npu_power_thermal": "UNKNOWN",
            "driver_compatibility": "UNKNOWN",
            "health_verified": False,
            "environment_readiness": record.environment.readiness,
            "environment_blockers": list(record.environment.blockers),
            "core_verdict": record.specification.compatibility.verdict.value,
            "core_fit": core_fit(state),
            "sensor_binding": state.data_compatibility.model_dump(mode="json")
            if state.data_compatibility
            else None,
            "input_transport": state.agent.input_transport,
            "output_transport": state.agent.output_transport,
            "working_directory": record.specification.working_directory.model_dump(mode="json"),
            "rollback_executed": False,
            "execution_authority": False,
        }
        if "standalone-live-evidence.json" in state.artifacts:
            from adaptive_agent_harness.runtime.standalone import inspect_standalone

            manifest["runtime_evidence"] = inspect_standalone(
                Path(state.simulation_review_path), state.artifacts["standalone-live-evidence.json"]
            )
            manifest["runtime_scope"] = (
                "Fixture amd64 Docker Harness on current host; not ARM64/physical edge device"
            )
        return _artifact(
            state.model_copy(
                update={
                    "porting_manifest_path": str(
                        Path(state.workspace_root) / "porting-manifest.json"
                    )
                }
            ),
            "porting-manifest.json",
            manifest,
        )

    return _mutate(path, "EXPORT_PORTING", apply)


def project_view(state: IncubationProject, command="/project"):
    if command not in COMMANDS:
        raise ValueError("INCUBATION_COMMAND_UNKNOWN")
    if command == "/adaptation" and state.adaptation_plan_path:
        plan = load_adaptation_plan(state)
        summary = {
            "command": command,
            "scope": "RESOURCE_SIMULATION_STATIC_PLAN",
            "generation": plan.generation,
            "dimensions": {k: v.model_dump(mode="json") for k, v in plan.dimensions.items()},
            "benchmark": plan.benchmark,
            "porting": plan.porting,
            "optimization_verified": False,
            "execution_authority": False,
            "phase6a": state.phase6a,
        }
        return {
            "objective": state.objective,
            "current_liveness": "UNKNOWN",
            "execution_authority": False,
            "Phase6A": state.phase6a,
            "data": summary,
        }
    data = {
        "/project": {"objective": state.objective, "next": next_step(state)},
        "/agent": state.agent.model_dump(mode="json")
        if state.agent
        else {"status": "NOT_REGISTERED"},
        "/hardware": state.hardware.model_dump(mode="json")
        if state.hardware
        else {"status": "NOT_REGISTERED"},
        "/harness": {
            "status": "GENERATED_STATIC" if state.harness else "NOT_GENERATED",
            "core": state.harness.specification.compatibility.verdict.value
            if state.harness
            else "UNKNOWN",
            "package": state.harness.package_directory if state.harness else None,
            "resources_enforced": False,
            "static_readiness": state.harness.specification.static_readiness.value
            if state.harness
            else "UNKNOWN",
            "unknowns": state.harness.specification.unknowns if state.harness else (),
            "blockers": state.harness.blockers if state.harness else (),
        },
        "/maps": {
            "origin": state.world_origin,
            "inspection": state.world.model_dump(mode="json") if state.world else None,
            "user_map_live": "NOT_TESTED",
        },
        "/simulation": {
            "checkpoint": state.simulation_state_path,
            "review": state.simulation_review_path,
            "status": "PREPARED_REVIEW_REQUIRED" if state.simulation_state_path else "NOT_PREPARED",
            "user_agent_live": "NOT_TESTED",
            "vision_input_plan": state.vision_input_plan_path,
            "vision_input_execution": "NOT_VERIFIED",
            "vision_output_validation": state.vision_output_validation_path,
        },
        "/benchmark": {"status": "OPTIONAL_NOT_REQUESTED"},
        "/adaptation": {
            "status": "STATIC_PLAN_PREPARED" if state.adaptation_plan_path else "NOT_EVALUATED",
            "plan": state.adaptation_plan_path,
            "automatic_adoption": False,
            "optimization_verified": False,
        },
        "/porting-status": {
            "manifest": state.porting_manifest_path,
            "readiness": "STATIC_PACKAGE_PREPARED"
            if state.porting_manifest_path
            else "NOT_PREPARED",
            "device_execution": "UNKNOWN",
            "environment_readiness": state.harness.environment.readiness
            if state.harness
            else "UNKNOWN",
            "environment_blockers": state.harness.environment.blockers if state.harness else (),
        },
        "/history": {
            "events": [e.model_dump(mode="json") for e in state.reports.audit],
            "artifacts": state.artifacts,
        },
    }[command]
    if command == "/simulation" and state.agent and not state.agent.input_topics:
        data.update(
            readiness="BLOCKED",
            blockers=["ROS2_TOPIC_INPUT_NOT_DECLARED", "SEMANTIC_ADAPTER_REQUIRED"],
            input_kind=state.agent.kind,
            input_schema=state.agent.input_schema.model_dump(mode="json")
            if state.agent.input_schema
            else None,
            adapter_scope="No semantic conversion from PX4 telemetry is inferred or executed",
        )
    if (
        command == "/simulation"
        and state.agent
        and (
            state.agent.input_transport == "FILE_CLI"
            or state.agent.output_transport in {"FILES", "JSON_DOCUMENT_STDOUT"}
        )
    ):
        data.update(
            readiness="BLOCKED",
            blockers=list(
                dict.fromkeys(
                    [*data.get("blockers", []), "SIMULATION_IO_TRANSPORT_ADAPTER_REQUIRED"]
                )
            ),
            input_transport=state.agent.input_transport,
            output_transport=state.agent.output_transport,
        )
    if command in ("/simulation", "/benchmark", "/adaptation") and state.simulation_state_path:
        from adaptive_agent_harness.orchestration.simulation_incubation import (
            inspect_simulation,
            simulation_view,
        )

        data["simulation_checkpoint"] = simulation_view(
            inspect_simulation(Path(state.simulation_state_path)), command
        )
    if command in ("/agent", "/hardware", "/harness", "/simulation", "/porting-status"):
        data["core_fit"] = core_fit(state)
        data["sensor_requirements"] = [
            r.model_dump(mode="json") for r in (state.sensor_requirements or ())
        ]
        data["data_profile"] = (
            state.data_profile.model_dump(mode="json") if state.data_profile else None
        )
        data["sensor_binding"] = (
            state.data_compatibility.model_dump(mode="json") if state.data_compatibility else None
        )
        data["sensor_adapter_live"] = "NOT_TESTED"
        if state.data_compatibility and state.data_compatibility.verdict not in {"DIRECT"}:
            data["data_blockers"] = [
                c.reason
                for b in state.data_compatibility.bindings
                if b.required
                for c in b.checks
                if c.verdict in {"UNKNOWN", "INCOMPATIBLE"}
            ]
            if command in ("/simulation", "/porting-status"):
                data["readiness"] = "BLOCKED"
    if "standalone-generation.json" in state.artifacts:
        data["standalone_harness"] = {
            "status": "PREPARED_NOT_EXECUTED",
            "resource_enforcement": "NOT_OBSERVED",
        }
        if "standalone-live-evidence.json" in state.artifacts:
            from adaptive_agent_harness.runtime.standalone import inspect_standalone

            data["standalone_harness"] = inspect_standalone(
                Path(state.simulation_review_path), state.artifacts["standalone-live-evidence.json"]
            )
    return {
        "objective": state.objective,
        "current_liveness": "UNKNOWN",
        "execution_authority": False,
        "Phase6A": state.phase6a,
        "data": data,
    }


def collect_vision_output(
    path: Path,
    run_directory: Path,
    *,
    expected_video_sha256: str,
    expected_frames: int,
    output_contract: str = "MOG2_CSV_V1",
    exit_code: int | None = None,
    interrupted: bool = False,
    image_contract: ImageFileResultContract | None = None,
    input_directory: Path | None = None,
) -> IncubationProject:
    """Persist owned native output validation; never infer a successful Live execution."""
    from pydantic import TypeAdapter

    from adaptive_agent_harness.contracts.base import SHA256
    from adaptive_agent_harness.porting.vision_results import (
        collect_image_file_result,
        collect_integration_snapshot,
        collect_vision_result,
        vision_output_columns,
    )

    TypeAdapter(SHA256).validate_python(expected_video_sha256)
    if output_contract not in {"MOG2_CSV_V1", "INTEGRATION_JSON_V1", "IMAGE_JSON_V1"}:
        raise ValueError("VISION_UNKNOWN_OUTPUT_CONTRACT")
    if output_contract == "INTEGRATION_JSON_V1" and type(exit_code) is not int:
        raise ValueError("VISION_CONTROLLER_EXIT_CODE_REQUIRED")
    if output_contract == "IMAGE_JSON_V1":
        image_contract = ImageFileResultContract.model_validate(image_contract)
        if (
            type(exit_code) is not int
            or exit_code != 0
            or interrupted
            or type(expected_frames) is not int
            or expected_frames != 1
            or image_contract.input_sha256 != expected_video_sha256
            or input_directory is None
        ):
            raise ValueError("IMAGE_CONTROLLER_CONTRACT_REQUIRED")
    elif image_contract is not None or input_directory is not None:
        raise ValueError("IMAGE_CONTRACT_OPT_IN_REQUIRED")

    def apply(state):
        if state.agent is None or state.agent.input_transport != "FILE_CLI":
            raise ValueError("VISION_FILE_AGENT_CONTRACT_REQUIRED")
        verify_agent(state.agent)
        run = run_directory.absolute()
        if ".." in run.parts or not run.is_relative_to(Path(state.workspace_root) / "execution"):
            raise ValueError("VISION_OWNED_OUTPUT_REQUIRED")
        contract_source = (
            "tools/integration/__main__.py"
            if output_contract == "INTEGRATION_JSON_V1"
            else "src/pipeline.py"
        )
        source_hash = state.agent.analysis.source.file_hashes.get(contract_source)
        if output_contract != "IMAGE_JSON_V1" and source_hash is None:
            raise ValueError("VISION_OUTPUT_SOURCE_CONTRACT_REQUIRED")
        if output_contract == "IMAGE_JSON_V1":
            source = input_directory.absolute()
            if ".." in source.parts or not source.is_relative_to(
                Path(state.workspace_root) / "execution"
            ):
                raise ValueError("IMAGE_OWNED_INPUT_REQUIRED")
            if (
                image_contract.binding.agent_source_sha256
                != state.agent.analysis.source.content_sha256
                or image_contract.binding.source_files != state.agent.analysis.source.file_hashes
                or image_contract.binding.argv != state.agent.argv
            ):
                raise ValueError("IMAGE_REGISTERED_BINDING_MISMATCH")
            result = collect_image_file_result(run, source, image_contract)
            result["controller_reported_exit_code"] = exit_code
            result["execution_receipt_verified"] = False
        elif output_contract == "INTEGRATION_JSON_V1":
            result = collect_integration_snapshot(run, exit_code=exit_code, interrupted=interrupted)
            result["input_sha256_from_controller_contract"] = expected_video_sha256
            result["input_bytes_verified_by_collector"] = False
        else:
            columns = vision_output_columns(Path(state.agent.source_root), source_hash)
            result = collect_vision_result(
                run,
                expected_video_sha256=expected_video_sha256,
                expected_frames=expected_frames,
                columns=columns,
            )
        result["agent_source_sha256"] = state.agent.analysis.source.content_sha256
        name = "vision-output-validation-" + str(uuid4()) + ".json"
        updated = _artifact(state, name, result)
        return updated.model_copy(
            update={"vision_output_validation_path": str(Path(state.workspace_root) / name)}
        )

    return _mutate(path, "VALIDATE_VISION_OUTPUT", apply)


def prepare_vision_input(
    path: Path, policy: VisionFilePolicy, evidence: VisionInputEvidence
) -> IncubationProject:
    """Persist a source-bound Harness input proposal, never activate a file Agent."""
    policy = VisionFilePolicy.model_validate_json(policy.model_dump_json())
    evidence = VisionInputEvidence.model_validate_json(evidence.model_dump_json())

    def apply(state):
        if not state.agent or state.agent.input_transport != "FILE_CLI":
            raise ValueError("VISION_FILE_AGENT_CONTRACT_REQUIRED")
        verify_agent(state.agent)
        if evidence.agent_source_sha256 != state.agent.analysis.source.content_sha256:
            raise ValueError("VISION_AGENT_SOURCE_MISMATCH")
        if (
            evidence.scope != "OFFLINE"
            or evidence.agent_input_accepted
            or evidence.agent_output_verified
        ):
            raise ValueError("VISION_PLAN_NOT_LIVE_EVIDENCE")
        argv = list(state.agent.argv)
        if argv.count("--source") != 1 or argv.index("--source") + 1 == len(argv):
            raise ValueError("VISION_EXPLICIT_SOURCE_ARG_REQUIRED")
        argv[argv.index("--source") + 1] = "/work/input/video.avi"
        name = "vision-input-plan-" + str(uuid4()) + ".json"
        result = {
            "agent_source_sha256": evidence.agent_source_sha256,
            "policy": policy.model_dump(mode="json"),
            "stages": evidence.model_dump(mode="json"),
            "proposed_harness_argv": argv,
            "proposed_video_mount": {
                "destination": "/work/input/video.avi",
                "read_only": True,
                "source": None,
                "sha256": None,
            },
            "input_adapter": "VisionFileInputAdapter; capture then run; no Agent source patch",
            "data_fit": "UNKNOWN",
            "execution_authority": False,
            "blockers": [
                "ACTUAL_CAMERA_AND_BRIDGE_REQUIRED",
                "SEALED_VIDEO_HASH_REQUIRED",
                "FILE_DECODER_AND_AGENT_ABI_REQUIRED",
                "ZONES_GEOMETRY_REVIEW_REQUIRED",
                "FILE_OUTPUT_COLLECTOR_REQUIRED",
                "NEW_EXACT_SESSION_REQUIRED",
            ],
        }
        updated = _artifact(state, name, result)
        return updated.model_copy(
            update={"vision_input_plan_path": str(Path(state.workspace_root) / name)}
        )

    return _mutate(path, "PREPARE_VISION_INPUT", apply)


def register_sensor_contract(
    path: Path,
    *,
    requirement: SensorRequirement | None = None,
    source: SensorProvision | None = None,
    bind_to: str | None = None,
    inventory_complete: Fact[bool] | None = None,
) -> IncubationProject:
    """Typed CLI/TUI sensor declarations; no source import, device probe or execution."""
    from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine
    from adaptive_agent_harness.contracts.sensors import (
        DroneDataProfile,
        SensorProvision,
        SensorRequirement,
    )

    def apply(state):
        if state.agent is None or state.hardware is None:
            raise ValueError("REGISTER_AGENT_AND_HARDWARE_BEFORE_DATA")
        if state.harness is not None:
            raise ValueError("DATA_CONTRACT_FROZEN_AFTER_HARNESS")
        verify_agent(state.agent)
        requirements = list(state.sensor_requirements or ())
        old = state.data_profile or DroneDataProfile()
        sources = list(old.sources)
        bindings = dict(state.data_bindings or {})
        if requirement is not None:
            req = SensorRequirement.model_validate_json(requirement.model_dump_json())
            requirements = [r for r in requirements if r.name != req.name] + [req]
        if source is not None:
            src = SensorProvision.model_validate_json(source.model_dump_json())
            sources = [s for s in sources if s.name != src.name] + [src]
            if bind_to:
                bindings[bind_to] = src.name
        if len(requirements) > 64:
            raise ValueError("SENSOR_REQUIREMENT_LIMIT")
        profile = DroneDataProfile(
            hardware_sha256=content_hash(state.hardware.model_dump(mode="json")),
            sources=tuple(sources),
            inventory_complete=inventory_complete or old.inventory_complete,
        )
        report = CompatibilityEngine().assess_data(
            state.agent.analysis.source.content_sha256, tuple(requirements), profile, bindings
        )
        updated = state.model_copy(
            update={
                "sensor_requirements": tuple(requirements),
                "data_profile": profile,
                "data_bindings": bindings,
                "data_compatibility": report,
            }
        )
        return _artifact(
            updated,
            "sensor-data-contract-" + str(uuid4()) + ".json",
            {
                "agent_source_sha256": report.agent_source_sha256,
                "requirements": [r.model_dump(mode="json") for r in requirements],
                "profile": profile.model_dump(mode="json"),
                "report": report.model_dump(mode="json"),
                "core_fit": core_fit(updated),
                "adapter_execution_verified": False,
            },
        )

    return _mutate(path, "REGISTER_SENSOR_CONTRACT", apply)


def core_fit(state: IncubationProject) -> dict[str, object]:
    """Separate resource, data, runtime and simulation evidence; no aggregate false PASS."""
    from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine

    checks = ()
    if state.agent and state.hardware:
        checks = CompatibilityEngine().assess(state.agent.analysis, state.hardware.target).checks

    def verdict(areas):
        values = [c.verdict.value for c in checks if c.area in areas]
        return next(
            (v for v in ("UNSUPPORTED", "UNKNOWN", "ADAPT_REQUIRED", "FIT") if v in values),
            "UNKNOWN",
        )

    data = state.data_compatibility.verdict if state.data_compatibility else "UNKNOWN"
    runtime = state.harness.environment.readiness if state.harness else "UNKNOWN"
    return {
        "RESOURCE_FIT": verdict({"cpu_capacity", "ram_capacity", "gpu", "cuda"}),
        "DATA_FIT": data,
        "RUNTIME_FIT": runtime,
        "SIMULATION_FIT": "UNKNOWN",
        "execution_feasibility": "BLOCKED" if data == "INCOMPATIBLE" else "UNKNOWN",
        "execution_authority": False,
        "unknown_reasons": [
            "Runtime/simulation and actual Agent input require execution evidence",
            "Declaration, Topic reception and Agent consumption are separate stages",
        ],
    }


def next_step(state):
    if state.agent is None:
        return "agent register"
    if state.hardware is None:
        return "hardware register"
    if state.harness is None:
        return "harness generate"
    if state.simulation_state_path is None:
        if state.agent.input_transport == "FILE_CLI" or state.agent.output_transport in {
            "FILES",
            "JSON_DOCUMENT_STDOUT",
        }:
            return "Provide compatible sensor input/output adapters; porting prepare remains static"
        return "maps select (optional), simulation prepare"
    if state.porting_manifest_path is None:
        return "porting prepare"
    return "Review exact simulation scope; device execution remains UNKNOWN"


def load_adaptation_plan(state: IncubationProject):
    """Revalidate mutable artifact dictionaries and current input bindings."""
    from adaptive_agent_harness.contracts.edge_adaptation import EdgeAdaptationPlan
    from adaptive_agent_harness.porting.edge_adaptation import edge_input_hash

    if not state.adaptation_plan_path:
        raise ValueError("EDGE_PLAN_NOT_PREPARED")
    root = Path(state.workspace_root)
    name = state.adaptation_plan_path
    if name not in state.artifacts:
        raise ValueError("EDGE_PLAN_ARTIFACT_NOT_BOUND")
    raw, _ = read_regular(root, name, 16 * 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != state.artifacts[name]:
        raise ValueError("EDGE_PLAN_CHANGED")
    plan = EdgeAdaptationPlan.model_validate_json(raw)
    if plan.input_sha256 != edge_input_hash(state):
        raise ValueError("EDGE_PLAN_INPUT_CHANGED")
    if state.agent:
        verify_agent(state.agent)
    for path, expected in plan.dependency_input_hashes.items():
        p = Path(path)
        body, _ = read_regular(p.parent, p.name, 256 * 1024**2, reject_hardlinks=True)
        if hashlib.sha256(body).hexdigest() != expected:
            raise ValueError("EDGE_DEPENDENCY_ARTIFACT_CHANGED")
    return plan


def prepare_adaptation(path: Path, request=None):
    """Existing transactional project Artifact/Audit/SQLite writer, no Live."""
    from adaptive_agent_harness.contracts.edge_adaptation import EdgePreparationRequest

    request = request or EdgePreparationRequest()

    def apply(state):
        plan = PortingManager().plan_edge_adaptation(state, request)
        name = "edge-adaptation-" + str(uuid4()) + ".json"
        state = _artifact(state, name, plan.model_dump(mode="json"))
        return state.model_copy(update={"adaptation_plan_path": name})

    return _mutate(path, "PREPARE_EDGE_ADAPTATION", apply)
