"""Flags and TUI share one offline onboarding dispatcher; no editable JSON required."""

import argparse
import json
import shlex
from pathlib import Path

from adaptive_agent_harness.contracts.base import Fact, known
from adaptive_agent_harness.contracts.data import DataField, DataSchema
from adaptive_agent_harness.contracts.harness import BaseImage, ContainerPlatform
from adaptive_agent_harness.contracts.profiles import (
    DeploymentCapabilities,
    ExecutionMode,
    HardwareInfo,
    OperationalRequirements,
    PlatformInfo,
    ResourceCapacity,
    RuntimeInfo,
    TargetProfile,
)
from adaptive_agent_harness.contracts.user_incubation import (
    AgentRegistrationInput,
    HardwareRegistration,
)
from adaptive_agent_harness.orchestration import user_incubation as workflow


def parser():
    p = argparse.ArgumentParser(prog="aah onboarding", exit_on_error=False)
    p.add_argument("--state", type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--project", type=Path, default=Path.cwd())
    init.add_argument("--output", type=Path, required=True)
    init.add_argument("--objective", required=True)
    agent = sub.add_parser("agent")
    agent.add_argument("action", choices=["register"])
    agent.add_argument("--source", type=Path, required=True)
    agent.add_argument("--kind", choices=["PYTHON", "ROS2", "CONTAINER"], required=True)
    agent.add_argument("--origin", choices=["USER", "FIXTURE"], default="USER")
    agent.add_argument("--entrypoint", required=True)
    agent.add_argument(
        "--argv", required=True, help="Quoted argv parsed with shlex; never passed to a shell"
    )
    agent.add_argument("--image", required=True)
    agent.add_argument("--image-platform", choices=[p.value for p in ContainerPlatform])
    agent.add_argument("--python-version")
    agent.add_argument("--architecture", choices=["x86_64", "aarch64"])
    agent.add_argument("--os")
    agent.add_argument("--min-cores", type=int)
    agent.add_argument("--min-ram-mib", type=int)
    agent.add_argument("--gpu", choices=["yes", "no", "unknown"], default="unknown")
    agent.add_argument("--cuda", choices=["yes", "no", "unknown"], default="unknown")
    agent.add_argument("--npu")
    agent.add_argument("--network", choices=["yes", "no", "unknown"], default="unknown")
    agent.add_argument("--ros")
    agent.add_argument("--topic", action="append", default=[], metavar="TOPIC=TYPE")
    agent.add_argument("--input-transport", choices=["FILE_CLI", "JSONL_STDIN", "ROS2_READ_ONLY"])
    agent.add_argument(
        "--output-transport", choices=["FILES", "JSONL_STDOUT", "JSON_DOCUMENT_STDOUT"]
    )
    agent.add_argument("--workdir")
    agent.add_argument("--resource-file", action="append", default=[])
    agent.add_argument("--exclude-source-dir", action="append", default=[])
    agent.add_argument("--input-field", action="append", default=[], metavar="NAME:TYPE")
    agent.add_argument("--output-field", action="append", default=[], metavar="NAME:TYPE")
    for direction in ("input", "output"):
        agent.add_argument(f"--{direction}-nullable", action="append", default=[], metavar="NAME")
        agent.add_argument(f"--{direction}-optional", action="append", default=[], metavar="NAME")
        agent.add_argument(f"--allow-extra-{direction}", action="store_true")
    agent.add_argument("--health")
    agent.add_argument("--shutdown")
    agent.add_argument("--source-complete", action="store_true")
    hardware = sub.add_parser("hardware")
    hardware.add_argument("action", choices=["register"])
    hardware.add_argument("--name", required=True)
    hardware.add_argument("--architecture", required=True, choices=["x86_64", "aarch64"])
    hardware.add_argument("--cores", required=True, type=int)
    hardware.add_argument("--ram-gib", required=True, type=int)
    hardware.add_argument("--swap-gib", type=int)
    hardware.add_argument("--storage-gib", type=int)
    hardware.add_argument("--os", required=True)
    hardware.add_argument("--kernel")
    hardware.add_argument("--python-version")
    hardware.add_argument("--docker", choices=["yes", "no", "unknown"], default="unknown")
    hardware.add_argument("--gpu", choices=["yes", "no", "unknown"], default="unknown")
    hardware.add_argument("--cuda", choices=["yes", "no", "unknown"], default="unknown")
    hardware.add_argument("--npu")
    hardware.add_argument("--sensor", action="append", default=[])
    hardware.add_argument("--driver", action="append", default=[])
    hardware.add_argument("--ros")
    hardware.add_argument("--network")
    hardware.add_argument("--cpu-frequency-hz", type=int)
    hardware.add_argument("--container-runtime")
    hardware.add_argument("--dds")
    hardware.add_argument("--power-watts", type=float)
    adaptation = sub.add_parser("adaptation")
    adaptation.add_argument("--state", type=Path, default=argparse.SUPPRESS)
    adaptation.add_argument("action", choices=["prepare", "inspect"])
    adaptation.add_argument("--input", type=Path, help="Pinned offline dependency request JSON")
    adaptation.add_argument("--generate-harness", action="store_true")
    adaptation.add_argument("--cpu", type=float)
    adaptation.add_argument("--ram-mib", type=int)
    harness = sub.add_parser("harness")
    harness.add_argument("action", choices=["generate"])
    harness.add_argument("--cpu", required=True, type=float)
    harness.add_argument("--ram-mib", required=True, type=int)
    harness.add_argument(
        "--runtime-state",
        type=Path,
        help="Generate the actual fixed simulation/Agent Harness package",
    )
    maps = sub.add_parser("maps")
    maps.add_argument("action", choices=["select", "list"])
    maps.add_argument("--world")
    maps.add_argument("--runtime-state", type=Path)
    sim = sub.add_parser("simulation")
    sim.add_argument("action", choices=["prepare", "run"])
    sim.add_argument("--runtime-state", type=Path)
    sim.add_argument("--approvals", type=Path)
    sim.add_argument("--review-sha256")
    porting = sub.add_parser("porting")
    porting.add_argument("action", choices=["prepare"])
    data = sub.add_parser("data")
    actions = data.add_subparsers(dest="data_action", required=True)
    for action in ("require", "provide"):
        item = actions.add_parser(action)
        item.add_argument("--name", required=True)
        item.add_argument(
            "--kind", required=True, choices=["IMAGE", "CAMERA_INFO", "TELEMETRY", "VECTOR3"]
        )
        item.add_argument("--transport", choices=["ROS2_READ_ONLY", "FILE_VIDEO", "CAMERA"])
        for flag in (
            "message-type",
            "topic",
            "encoding",
            "frame-id",
            "coordinate-system",
            "units",
            "timestamp-source",
        ):
            item.add_argument("--" + flag)
        for flag in ("width", "height"):
            item.add_argument("--" + flag, type=int)
        item.add_argument("--rate-hz", type=float)
        item.add_argument("--reliability", choices=["BEST_EFFORT", "RELIABLE"])
        item.add_argument("--durability", choices=["VOLATILE", "TRANSIENT_LOCAL"])
        item.add_argument("--synchronized", choices=["yes", "no", "unknown"], default="unknown")
        item.add_argument("--calibration", choices=["yes", "no", "unknown"], default="unknown")
        if action == "require":
            item.add_argument("--optional", action="store_true")
            item.add_argument("--calibration-required", action="store_true")
            item.add_argument("--allow-resize", action="store_true")
            item.add_argument("--allow-throttle", action="store_true")
            item.add_argument("--allow-ned-enu", action="store_true")
            item.add_argument("--timeout-seconds", type=float)
            item.add_argument("--schema-description")
        else:
            item.add_argument("--for-input")
            item.add_argument("--sensor")
            item.add_argument("--driver")
            item.add_argument("--available", choices=["yes", "no", "unknown"], default="unknown")
            item.add_argument(
                "--inventory-complete", choices=["yes", "no", "unknown"], default="unknown"
            )
    show = sub.add_parser("show")
    show.add_argument(
        "--command", dest="view_command", choices=workflow.COMMANDS, default="/project"
    )
    return p


def declared(value):
    return (
        Fact()
        if value is None
        else known(value, "User onboarding declaration; not device observation")
    )


def boolean(value):
    return declared(None if value == "unknown" else value == "yes")


def mapping(values, separator):
    result = {}
    for item in values:
        key, found, value = item.partition(separator)
        if not found or not key or not value or key in result:
            raise ValueError("ONBOARDING_DUPLICATE_OR_INVALID_MAPPING")
        result[key] = value
    return result


def schema(values, nullable=(), optional=(), allow_extra=False):
    fields = mapping(values, ":")
    if not (set(nullable) | set(optional)).issubset(fields) or (allow_extra and not fields):
        raise ValueError("SCHEMA_FIELD_MODIFIER_WITHOUT_FIELD")
    return (
        DataSchema(
            fields={
                k: DataField(type=v, nullable=k in nullable, required=k not in optional)
                for k, v in fields.items()
            },
            allow_extra=allow_extra,
        )
        if fields
        else None
    )


def dispatch(values, *, state_path=None):
    args = parser().parse_args(values)
    state_path = state_path or args.state
    if args.command == "init":
        if state_path is not None:
            raise ValueError("INIT_REQUIRES_FRESH_OUTPUT_NOT_EXISTING_STATE")
        path = workflow.create_project(args.project, args.output, args.objective)
        return {"state": str(path), **workflow.project_view(workflow.load_project(path))}
    if state_path is None:
        raise ValueError("ONBOARDING_STATE_REQUIRED")
    if args.command == "adaptation":
        from adaptive_agent_harness.contracts.edge_adaptation import EdgePreparationRequest
        from adaptive_agent_harness.harness._utils import read_regular

        if args.action == "inspect" and (
            args.input or args.generate_harness or args.cpu is not None or args.ram_mib is not None
        ):
            raise ValueError("EDGE_INSPECT_READ_ONLY_OPTIONS_REQUIRED")
        if args.action == "prepare":
            if args.generate_harness and (args.cpu is None or args.ram_mib is None):
                raise ValueError("EDGE_EXPLICIT_HARNESS_RESOURCE_LIMITS_REQUIRED")
            request = EdgePreparationRequest()
            if args.input:
                path = args.input.absolute()
                raw, _ = read_regular(path.parent, path.name, 1024**2, reject_hardlinks=True)
                request = EdgePreparationRequest.model_validate_json(raw)
            state = workflow.prepare_adaptation(state_path, request)
            if args.generate_harness:
                state = workflow.generate_harness(
                    state_path, cpu=args.cpu, ram_bytes=args.ram_mib * 2**20
                )
        else:
            state = workflow.load_project(state_path)
        return workflow.load_adaptation_plan(state).model_dump(mode="json")
    path = Path(state_path).absolute()
    if args.command == "show":
        return workflow.project_view(workflow.load_project(path), args.view_command)
    if args.command == "data":
        from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement

        fields = {"name": args.name, "kind": args.kind}
        for field in (
            "transport",
            "message_type",
            "topic",
            "encoding",
            "width",
            "height",
            "rate_hz",
            "reliability",
            "durability",
            "frame_id",
            "coordinate_system",
            "units",
            "timestamp_source",
        ):
            fields[field] = declared(getattr(args, field))
        for field in ("synchronized", "calibration"):
            fields[field] = boolean(getattr(args, field))
        if args.data_action == "require":
            fields.update(
                required=not args.optional,
                calibration_required=args.calibration_required,
                allow_resize=args.allow_resize,
                allow_throttle=args.allow_throttle,
                allow_ned_enu=args.allow_ned_enu,
                timeout_seconds=declared(args.timeout_seconds),
                schema_description=declared(args.schema_description),
            )
            state = workflow.register_sensor_contract(path, requirement=SensorRequirement(**fields))
        else:
            fields.update(
                sensor=declared(args.sensor),
                driver=declared(args.driver),
                available=boolean(args.available),
            )
            state = workflow.register_sensor_contract(
                path,
                source=SensorProvision(**fields),
                bind_to=args.for_input,
                inventory_complete=boolean(args.inventory_complete),
            )
        return workflow.project_view(state, "/hardware")
    if args.command == "agent":
        req = OperationalRequirements(
            os=declared(args.os),
            architecture=declared(args.architecture),
            min_cpu_cores=declared(args.min_cores),
            min_ram_bytes=declared(
                args.min_ram_mib * 2**20 if args.min_ram_mib is not None else None
            ),
            gpu_required=boolean(args.gpu),
            cuda_required=boolean(args.cuda),
            execution_mode=declared(ExecutionMode.DOCKER),
        )
        agent = AgentRegistrationInput(
            origin=args.origin,
            kind=args.kind,
            source_root=str(args.source.absolute()),
            entrypoint=args.entrypoint,
            argv=tuple(shlex.split(args.argv)),
            image=BaseImage(
                reference=args.image,
                platforms=(ContainerPlatform(args.image_platform),) if args.image_platform else (),
                python_version=declared(args.python_version),
            ),
            requirements=req,
            input_topics=mapping(args.topic, "="),
            input_transport=args.input_transport,
            output_transport=args.output_transport,
            working_directory=declared(args.workdir) if args.workdir else None,
            resource_files=tuple(args.resource_file),
            excluded_directories=tuple(args.exclude_source_dir),
            input_schema=schema(
                args.input_field, args.input_nullable, args.input_optional, args.allow_extra_input
            ),
            output_schema=schema(
                args.output_field,
                args.output_nullable,
                args.output_optional,
                args.allow_extra_output,
            ),
            ros_distribution=declared(args.ros),
            npu_requirement=declared(args.npu),
            network_required=boolean(args.network),
            health=declared(args.health),
            shutdown=declared(args.shutdown),
            source_complete=declared(True) if args.source_complete else Fact(),
        )
        state = workflow.register_agent(path, agent)
        command = "/agent"
    elif args.command == "hardware":
        if (
            args.cores <= 0
            or args.ram_gib <= 0
            or any(v is not None and v < 0 for v in (args.swap_gib, args.storage_gib))
        ):
            raise ValueError("HARDWARE_CAPACITY_INVALID")
        docker = boolean(args.docker)
        hardware = HardwareRegistration(
            target=TargetProfile(
                name=args.name,
                hardware=HardwareInfo(
                    platform=PlatformInfo(
                        os=declared(args.os), architecture=declared(args.architecture)
                    ),
                    resources=ResourceCapacity(
                        cpu_cores=declared(args.cores),
                        ram_bytes=declared(args.ram_gib * 2**30),
                        storage_available_bytes=declared(args.storage_gib * 2**30)
                        if args.storage_gib is not None
                        else None,
                    ),
                    gpu_present=boolean(args.gpu),
                ),
                runtimes=(
                    RuntimeInfo(
                        name="python",
                        version=declared(args.python_version),
                        available=declared(True) if args.python_version else Fact(),
                    ),
                ),
                deployment=DeploymentCapabilities(
                    docker_cli=docker, docker_access=docker, docker=docker, cuda=boolean(args.cuda)
                ),
            ),
            kernel=declared(args.kernel),
            swap_bytes=declared(args.swap_gib * 2**30 if args.swap_gib is not None else None),
            npu=declared(args.npu),
            sensors=tuple(args.sensor),
            drivers=tuple(args.driver),
            ros_distribution=declared(args.ros),
            network=declared(args.network),
            cpu_frequency_hz=declared(args.cpu_frequency_hz)
            if args.cpu_frequency_hz is not None
            else None,
            container_runtime=declared(args.container_runtime) if args.container_runtime else None,
            dds=declared(args.dds) if args.dds else None,
            power_budget_watts=declared(args.power_watts) if args.power_watts is not None else None,
        )
        state = workflow.register_hardware(path, hardware)
        command = "/hardware"
    elif args.command == "harness":
        state = workflow.generate_harness(
            path, cpu=args.cpu, ram_bytes=args.ram_mib * 2**20, runtime_state=args.runtime_state
        )
        command = "/harness"
    elif args.command == "maps":
        from adaptive_agent_harness.orchestration.simulation_incubation import inspect_simulation
        from adaptive_agent_harness.porting.user_world import discover_user_worlds

        if args.action == "list":
            state = workflow.load_project(path)
            return {
                "worlds": discover_user_worlds(Path(state.project_root)),
                "execution_authority": False,
            }
        if not args.world or not args.runtime_state:
            raise ValueError("MAP_SELECTION_AND_RUNTIME_CAPABILITIES_REQUIRED")
        capabilities = inspect_simulation(args.runtime_state.absolute()).plan.request.capabilities
        state = workflow.bind_user_map(path, args.world, capabilities)
        command = "/maps"
    elif args.command == "simulation":
        if args.action == "prepare":
            if not args.runtime_state:
                raise ValueError("QUALIFIED_RUNTIME_STATE_REQUIRED")
            state = workflow.prepare_simulation(path, args.runtime_state)
        else:
            from adaptive_agent_harness.contracts.integration import IntegrationApproval
            from adaptive_agent_harness.harness._utils import read_regular
            from adaptive_agent_harness.runtime.standalone import run_standalone

            if not args.approvals or not args.review_sha256:
                raise ValueError("FRESH_EXACT_STANDALONE_SESSION_APPROVAL_REQUIRED")
            state = workflow.load_project(path)
            raw, _ = read_regular(
                args.approvals.absolute().parent, args.approvals.name, 65536, reject_hardlinks=True
            )
            grants = tuple(IntegrationApproval.model_validate(a) for a in json.loads(raw))
            run_standalone(Path(state.simulation_review_path), args.review_sha256, grants)
            state = workflow.load_project(path)
        command = "/simulation"
    else:
        state = workflow.export_porting(path)
        command = "/porting-status"
    return workflow.project_view(state, command)


def main(argv=None):
    try:
        result = dispatch(argv)
    except (OSError, ValueError, RuntimeError, argparse.ArgumentError) as error:
        print(
            json.dumps(
                {
                    "status": "BLOCKED",
                    "error_type": type(error).__name__,
                    "execution_authority": False,
                }
            )
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0
