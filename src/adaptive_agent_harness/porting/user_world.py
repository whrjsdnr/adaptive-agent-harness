"""Bounded local SDF inspection owned by SimulationAdapter, with no runtime calls."""

import hashlib
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import ContainerHarnessRequest
from adaptive_agent_harness.contracts.profiles import AgentProfile, HostProfile, TargetProfile
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.contracts.user_world import (
    CameraBridgeBinding,
    GazeboWorldCapabilities,
    SimulationTopicBinding,
    UserWorldHarnessPlan,
    UserWorldInspection,
    WorldResource,
    WorldSensor,
)
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator


class WorldValidationError(ValueError):
    def __init__(self, code: str, path: str = ""):
        self.code = code
        super().__init__(code + (":" + path if path else ""))


def maps_directory(project: Path, *, create: bool = False) -> Path:
    """Creation is explicit; inspecting a project never creates or edits its maps."""
    project = project.absolute()
    no_symlink_ancestors(project)
    if not project.is_dir():
        raise WorldValidationError("WORLD_PROJECT_MISSING")
    root = project / "maps"
    no_symlink_ancestors(root)
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    if not root.is_dir():
        raise WorldValidationError("MAPS_DIRECTORY_MISSING")
    return root


def discover_user_worlds(project: Path) -> tuple[str, ...]:
    root = maps_directory(project)
    worlds = []
    count = 0

    # Never descend directory symlinks. A selected file link is checked by inspect.
    def walk_error(error):
        raise WorldValidationError("WORLD_DIRECTORY_UNREADABLE") from error

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        count += len(dirs) + len(files)
        if count > 10000:
            raise WorldValidationError("WORLD_DISCOVERY_LIMIT")
        dirs[:] = sorted(d for d in dirs if not (Path(directory) / d).is_symlink())
        for name in sorted(files):
            if Path(name).suffix.lower() in (".sdf", ".world"):
                worlds.append(str((Path(directory) / name).relative_to(root)))
    return tuple(sorted(worlds))


def inspect_user_world(
    project: Path,
    selected_world: str,
    capabilities: GazeboWorldCapabilities | None = None,
) -> UserWorldInspection:
    """Inspect a closed local resource set; libsdformat/runtime checks remain UNKNOWN."""
    return inspect_world_resources(maps_directory(project), selected_world, capabilities)


def inspect_world_resources(
    resource_root: Path,
    selected_world: str,
    capabilities: GazeboWorldCapabilities | None = None,
) -> UserWorldInspection:
    """Share the same checks for a qualified runtime's existing default world.

    This does not register the root as user maps or attest runtime qualification.
    The caller must independently bind a default world to its accepted inventory.
    """
    caps = capabilities or GazeboWorldCapabilities()
    root = resource_root.absolute()
    no_symlink_ancestors(root)
    if not root.is_dir():
        raise WorldValidationError("WORLD_RESOURCE_ROOT_MISSING")
    resources = {}
    symlinks = {}
    sensors = []
    plugins = set()
    unknowns = {"SDF_SCHEMA_RUNTIME_VALIDATION_REQUIRED", "SENSOR_PLUGIN_RUNTIME_UNVERIFIED"}
    parsed = {}
    active = set()
    total = 0

    def resolve(path: Path) -> Path:
        # Check the lexical path before resolving, and every encountered link target.
        if not path.is_relative_to(root):
            raise WorldValidationError("WORLD_PATH_ESCAPE")
        try:
            for prefix in reversed((path, *path.parents)):
                if prefix.is_relative_to(root) and prefix.is_symlink():
                    target = prefix.resolve(strict=True)
                    if not target.is_relative_to(root):
                        raise WorldValidationError("WORLD_SYMLINK_ESCAPE")
                    symlinks[str(prefix.relative_to(root))] = str(target.relative_to(root))
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise WorldValidationError("WORLD_RESOURCE_MISSING_OR_LINK_CYCLE") from error
        if not resolved.is_relative_to(root):
            raise WorldValidationError("WORLD_PATH_ESCAPE")
        if len(symlinks) > 256:
            raise WorldValidationError("WORLD_RESOURCE_LIMIT")
        return resolved

    def read(path: Path, *, xml: bool = False) -> tuple[Path, bytes]:
        nonlocal total
        path = resolve(path)
        relative = str(path.relative_to(root))
        try:
            raw, _ = read_regular(
                root, relative, 4 * 1024**2 if xml else 64 * 1024**2, reject_hardlinks=True
            )
        except ValueError as error:
            raise WorldValidationError("WORLD_UNSAFE_OR_OVERSIZED_RESOURCE", relative) from error
        record = WorldResource(
            path=relative, sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw)
        )
        if relative in resources and resources[relative] != record:
            # Contract creation timestamps differ; compare the data fields only.
            if content_hash(resources[relative].model_dump(mode="json")) != content_hash(
                record.model_dump(mode="json")
            ):
                raise WorldValidationError("WORLD_RESOURCE_CHANGED", relative)
        if relative not in resources:
            total += len(raw)
        resources[relative] = record
        if len(resources) > 256 or total > 256 * 1024**2:
            raise WorldValidationError("WORLD_RESOURCE_LIMIT")
        return path, raw

    def xml_tree(path: Path):
        path, raw = read(path, xml=True)
        try:
            text = raw.decode("utf-8-sig")
            if "\x00" in text or "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
                raise WorldValidationError("WORLD_XML_DECLARATION_FORBIDDEN")
            tree = ET.fromstring(text)
        except (UnicodeError, ET.ParseError) as error:
            raise WorldValidationError("WORLD_XML_INVALID") from error
        if sum(1 for _ in tree.iter()) > 10000:
            raise WorldValidationError("WORLD_XML_NODE_LIMIT")
        return path, tree

    def resource_uri(text: str, parent: Path) -> None:
        text = unquote(text.strip())
        uri = urlsplit(text)
        if uri.query or uri.fragment or "\x00" in text or "\\" in text:
            raise WorldValidationError("WORLD_URI_INVALID")
        if uri.scheme == "model":
            if not uri.netloc or uri.netloc in (".", ".."):
                raise WorldValidationError("WORLD_URI_INVALID")
            path = root / "models" / uri.netloc / uri.path.lstrip("/")
        elif uri.scheme or uri.netloc or Path(text).is_absolute():
            raise WorldValidationError("WORLD_EXTERNAL_RESOURCE_FORBIDDEN")
        else:
            path = parent / text
        path = resolve(path)
        if path.is_dir():
            config_path, config = xml_tree(path / "model.config")
            entries = config.findall("sdf")
            if config.tag != "model" or len(entries) != 1 or not entries[0].text:
                raise WorldValidationError("WORLD_MODEL_CONFIG_UNSUPPORTED")
            model_path = resolve(config_path.parent / entries[0].text.strip())
            visit(model_path, model=True)
        elif path.suffix.lower() in (".sdf", ".world"):
            visit(path, model=True)
        else:
            read(path)
            if path.suffix.lower() in (".dae", ".obj", ".mtl", ".gltf"):
                unknowns.add(
                    "ASSET_TRANSITIVE_REFERENCES_UNVERIFIED:" + str(path.relative_to(root))
                )

    def visit(path: Path, *, model: bool = False):
        path, tree = xml_tree(path)
        key = str(path.relative_to(root))
        if key in active:
            raise WorldValidationError("WORLD_INCLUDE_CYCLE", key)
        if key in parsed:
            return parsed[key]
        if len(active) >= 64:
            raise WorldValidationError("WORLD_INCLUDE_DEPTH_LIMIT")
        active.add(key)
        if tree.tag != "sdf" or not re.fullmatch(r"[0-9]+\.[0-9]+", tree.get("version", "")):
            raise WorldValidationError("WORLD_SDF_ROOT_OR_VERSION_INVALID")
        if caps.sdf_versions and tree.get("version") not in caps.sdf_versions:
            raise WorldValidationError("WORLD_SDF_VERSION_UNSUPPORTED")
        nodes = tree.findall("model" if model else "world")
        if len(nodes) != 1 or not nodes[0].get("name"):
            raise WorldValidationError("WORLD_SDF_CONTENT_UNSUPPORTED")
        for plugin in tree.iter("plugin"):
            filename = plugin.get("filename", "")
            if not filename or "/" in filename or "\\" in filename:
                raise WorldValidationError("WORLD_PLUGIN_PATH_UNSUPPORTED")
            if caps.plugin_filenames and filename not in caps.plugin_filenames:
                raise WorldValidationError("WORLD_PLUGIN_UNAVAILABLE", filename)
            plugins.add(filename)
        for sensor in tree.iter("sensor"):
            if not sensor.get("name") or not sensor.get("type"):
                raise WorldValidationError("WORLD_SENSOR_INVALID")
            sensors.append(
                WorldSensor(
                    name=sensor.get("name"),
                    sensor_type=sensor.get("type"),
                    gazebo_topic=sensor.findtext("topic"),
                )
            )
        for element in tree.iter():
            if element.tag in {
                "uri",
                "albedo_map",
                "normal_map",
                "roughness_map",
                "metalness_map",
                "emissive_map",
                "environment_map",
            }:
                if not element.text or not element.text.strip():
                    raise WorldValidationError("WORLD_EMPTY_RESOURCE_URI")
                resource_uri(element.text, path.parent)
        result = nodes[0].get("name"), tree.get("version")
        active.remove(key)
        parsed[key] = result
        return result

    selected = Path(selected_world)
    if selected.is_absolute() or not selected.parts or ".." in selected.parts:
        raise WorldValidationError("WORLD_SELECTION_INVALID")
    name, version = visit(root / selected)
    if not caps.sdf_versions or caps.runtime_manifest_sha256 is None:
        unknowns.add("GAZEBO_VERSION_COMPATIBILITY_UNVERIFIED")
    return UserWorldInspection(
        selected_world=selected_world,
        world_name=name,
        sdf_version=version,
        resources=tuple(resources[k] for k in sorted(resources)),
        symlinks=symlinks,
        sensors=tuple(sensors),
        plugins=tuple(sorted(plugins)),
        capabilities=caps,
        compatibility="DECLARED_SUPPORTED" if caps.sdf_versions else "UNKNOWN",
        unknowns=tuple(sorted(unknowns)),
    )


def revalidate_user_world(project: Path, expected: UserWorldInspection) -> None:
    current = inspect_user_world(project, expected.selected_world, expected.capabilities)
    if content_hash(current.model_dump(mode="json")) != content_hash(
        expected.model_dump(mode="json")
    ):
        raise WorldValidationError("WORLD_INPUT_CHANGED")


def plan_user_world(
    project: Path,
    selected_world: str,
    *,
    capabilities: GazeboWorldCapabilities,
    agent: AgentProfile,
    target: TargetProfile,
    host: HostProfile,
    request: ContainerHarnessRequest,
    benchmark: BaselinePlan,
    topic_bindings: tuple[SimulationTopicBinding, ...] = (),
) -> UserWorldHarnessPlan:
    """Reuse Core and Generator; preparing a map never loads Gazebo or executes Agent code."""
    world = inspect_user_world(project, selected_world, capabilities)
    core = CompatibilityEngine().assess(agent, target)
    spec = HarnessSpecificationGenerator().generate(agent, target, host, core, request)
    blockers = []
    if core.verdict.value != "FIT" or spec.unknowns:
        blockers.append("CORE_REVIEW_REQUIRED")
    if world.compatibility == "UNKNOWN" or capabilities.runtime_manifest_sha256 is None:
        blockers.append("GAZEBO_RUNTIME_CAPABILITIES_REQUIRED")
    if set(world.plugins) - set(capabilities.plugin_filenames):
        blockers.append("WORLD_PLUGIN_DEPENDENCIES_UNVERIFIED")
    sensor_topics = {s.gazebo_topic for s in world.sensors}
    for binding in topic_bindings:
        if binding.gazebo_topic not in sensor_topics:
            blockers.append("SENSOR_TOPIC_NOT_DECLARED:" + binding.gazebo_topic)
        if binding.type_compatibility != "DECLARED":
            blockers.append("ROS_BRIDGE_TYPE_UNKNOWN:" + binding.ros_topic)
    if any(u.startswith("ASSET_TRANSITIVE_REFERENCES_UNVERIFIED:") for u in world.unknowns):
        blockers.append("ASSET_DEPENDENCY_CLOSURE_UNKNOWN")
    return UserWorldHarnessPlan(
        world=world,
        world_sha256=content_hash(world.model_dump(mode="json")),
        specification=spec,
        hardware=target.hardware,
        benchmark=benchmark,
        topic_bindings=topic_bindings,
        requested_limits={
            "cpu_cores": spec.resource_limits.cpu_cores,
            "ram_bytes": spec.resource_limits.ram_bytes,
            "cpu_affinity": list(spec.placement.cpu_affinity) if spec.placement else [],
            "pids": spec.security.pids_limit,
            "network_mode": spec.network.effective_network_mode,
            "timeout_seconds": benchmark.timeout_seconds,
            "target_os": target.hardware.platform.os.value,
            "target_architecture": target.hardware.platform.architecture.value,
        },
        limitations=(
            "RESOURCE_LIMITS_NOT_OBSERVED",
            "SWAP_RUNTIME_POLICY_UNVERIFIED",
            "NETWORK_BANDWIDTH_LATENCY_LOSS_UNSUPPORTED",
            "OS_ARCH_NOT_EMULATED",
            "GPU_NPU_DRIVERS_SENSORS_POWER_THERMAL_UNKNOWN",
            *world.unknowns,
        ),
        status="BLOCKED" if blockers else "REVIEW_REQUIRED",
        blockers=tuple(blockers),
    )


def world_progress(world: UserWorldInspection) -> dict:
    return {
        "selected_world": world.selected_world,
        "world_name": world.world_name,
        "sensors": [s.model_dump(mode="json") for s in world.sensors],
        "world_sha256": content_hash(world.model_dump(mode="json")),
        "gazebo_compatibility": world.compatibility,
        "unknowns": list(world.unknowns),
        "simulation_connection": "NOT_STARTED",
        "agent_benchmark": "NOT_STARTED",
        "adaptation": "NOT_EVALUATED",
        "porting": "REVIEW_REQUIRED",
        "execution_authority": False,
    }


def world_plan_progress(plan: UserWorldHarnessPlan) -> dict:
    return {
        **world_progress(plan.world),
        "hardware_profile": plan.hardware.model_dump(mode="json"),
        "requested_limits": plan.requested_limits,
        "resource_enforcement": plan.resource_enforcement,
        "sensor_topic_bindings": [b.model_dump(mode="json") for b in plan.topic_bindings],
        "porting": plan.status,
        "blockers": list(plan.blockers),
        "limitations": list(plan.limitations),
    }


def inspect_sensor_definitions(
    resource_root: Path,
    paths: tuple[str, ...],
    *,
    active_models: tuple[str, ...] = ("x500",),
    active_worlds: tuple[str, ...] = ("default",),
) -> dict:
    """Read declared sensors from a pinned runtime inventory, never qualify publication.

    Unlike inspect_world_resources this is declaration inspection only: it neither
    accepts map assets nor resolves meshes, loads plugins or fetches resources.
    """
    root = resource_root.absolute()
    no_symlink_ancestors(root)
    if len(paths) > 256 or len(set(paths)) != len(paths):
        raise WorldValidationError("SENSOR_DEFINITION_INVENTORY_LIMIT")
    records, models, sensors, includes, plugins = {}, {}, [], [], []
    unsupported = []
    for relative in paths:
        raw, _ = read_regular(root, relative, 4 * 1024**2, reject_hardlinks=True)
        text = raw.decode("utf-8-sig")
        if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper() or "\x00" in text:
            raise WorldValidationError("WORLD_XML_DECLARATION_FORBIDDEN")
        records[relative] = hashlib.sha256(raw).hexdigest()
        try:
            tree = ET.fromstring(text)
        except ET.ParseError:
            unsupported.append({"source": relative, "reason": "XML_PARSE_UNSUPPORTED_BY_STDLIB"})
            continue
        if tree.tag != "sdf" or sum(1 for _ in tree.iter()) > 10000:
            raise WorldValidationError("WORLD_XML_NODE_LIMIT_OR_ROOT")
        records[relative] = hashlib.sha256(raw).hexdigest()
        model = tree.find("model")
        owner = (
            model.get("name")
            if model is not None
            else "world:" + str(tree.find("world").get("name"))
            if tree.find("world") is not None
            else None
        )
        if Path(relative).parts[0] == "models":
            owner = Path(relative).parts[1]
        if not owner or owner in models:
            unsupported.append({"source": relative, "reason": "SDF_FRAGMENT_OR_ALTERNATE_OWNER"})
            continue
        models[owner] = relative
        for inc in tree.iter("include"):
            uri = inc.findtext("uri")
            # PX4 also uses bare model identifiers (e.g. x500_mono_cam -> x500).
            # This is an inventory join, never filesystem or Fuel URI resolution.
            match = re.fullmatch(r"(?:model://)?([A-Za-z0-9_-]+)", uri or "")
            includes.append(
                {"owner": owner, "uri": uri, "model": match.group(1) if match else None}
            )
        for plugin in tree.iter("plugin"):
            plugins.append(
                {"owner": owner, "filename": plugin.get("filename"), "name": plugin.get("name")}
            )
        for sensor in tree.iter("sensor"):
            if not sensor.get("name") or not sensor.get("type"):
                raise WorldValidationError("WORLD_SENSOR_INVALID")
            image = sensor.find("camera/image")
            sensors.append(
                {
                    "owner": owner,
                    "source": relative,
                    "name": sensor.get("name"),
                    "type": sensor.get("type"),
                    "topic": sensor.findtext("topic"),
                    "declared_frame_id": sensor.findtext("gz_frame_id"),
                    "declared_camera_info_topic": sensor.findtext("camera/camera_info_topic"),
                    "declared_update_rate": sensor.findtext("update_rate"),
                    "encoding": (
                        image.findtext("format")
                        if image is not None and len(image.findall("format")) == 1
                        else None
                    ),
                    "declared_formats": (
                        [f.text for f in image.findall("format")] if image is not None else []
                    ),
                    "width": image.findtext("width") if image is not None else None,
                    "height": image.findtext("height") if image is not None else None,
                    "published": None,
                    "ros2_topic": None,
                }
            )
    active = set()

    def visit(owner, trail=()):
        if owner in trail:
            raise WorldValidationError("WORLD_INCLUDE_CYCLE")
        if len(trail) > 32:
            raise WorldValidationError("WORLD_INCLUDE_DEPTH_LIMIT")
        if owner in active:
            return
        active.add(owner)
        for inc in includes:
            if inc["owner"] == owner and inc["model"]:
                visit(inc["model"], (*trail, owner))

    for name in (*active_models, *("world:" + n for n in active_worlds)):
        visit(name)
    for sensor in sensors:
        sensor["in_selected_model_closure"] = sensor["owner"] in active
    return {
        "evidence": "STATIC_DECLARATIONS_NOT_TOPIC_RECEPTION",
        "files_sha256": records,
        "selected_models": active_models,
        "selected_worlds": active_worlds,
        "active_include_closure": sorted(active),
        "unresolved_selected_includes": [
            i
            for i in includes
            if i["owner"] in active and (not i["model"] or i["model"] not in models)
        ],
        "sensors": sensors,
        "unsupported_definition_files": unsupported,
        "includes": includes,
        "plugins": plugins,
        "execution_authority": False,
        "world_acceptance": "NOT_PERFORMED_BY_DECLARATION_INSPECTION",
    }


def plan_camera_bridge(bindings: tuple[CameraBridgeBinding, ...]) -> dict:
    """Render a bounded Jazzy GZ_TO_ROS review configuration, without execution.

    Topics must be supplied explicitly: SDF defaults are not discovered names.
    Installation, ABI, publication and Agent transport qualification belong to
    subsequent checks; even declared-supported types never imply DATA_FIT PASS.
    """
    if not bindings or len(bindings) > 8:
        raise WorldValidationError("CAMERA_BRIDGE_BINDING_LIMIT")
    bindings = tuple(CameraBridgeBinding.model_validate(b.model_dump()) for b in bindings)
    if len({b.ros_topic for b in bindings}) != len(bindings) or len(
        {b.gazebo_topic for b in bindings}
    ) != len(bindings):
        raise WorldValidationError("CAMERA_BRIDGE_DUPLICATE_TOPIC")
    configuration = [
        {
            "gz_topic_name": b.gazebo_topic,
            "ros_topic_name": b.ros_topic,
            "gz_type_name": "gz.msgs." + b.ros_type.rsplit("/", 1)[1],
            "ros_type_name": b.ros_type,
            "direction": "GZ_TO_ROS",
            "qos_profile": "SENSOR_DATA",
            "publisher_queue": 1,
            "subscriber_queue": 1,
            "lazy": False,
        }
        for b in bindings
    ]
    # All scalar strings are validated identifiers; no interpolation of SDF text.
    yaml = "".join(
        "- "
        + "\n  ".join(
            f"{key}: {str(value).lower() if isinstance(value, bool) else value}"
            for key, value in entry.items()
        )
        + "\n"
        for entry in configuration
    )
    return {
        "bindings": [b.model_dump(mode="json") for b in bindings],
        "configuration": configuration,
        "configuration_yaml": yaml,
        "configuration_sha256": hashlib.sha256(yaml.encode()).hexdigest(),
        "proposed_argv": [
            "/opt/ros/jazzy/lib/ros_gz_bridge/parameter_bridge",
            "--ros-args",
            "-p",
            "config_file:=/opt/harness/camera-bridge.yaml",
            "-p",
            "override_timestamps_with_wall_time:=false",
        ],
        "status": "PLANNED_NOT_EXECUTABLE",
        "data_fit": "NOT_EVALUATED",
        "execution_authority": False,
        "limitations": [
            "PACKAGE_VERSION_ARCH_SHA_SIGNATURE_AND_ABI_REQUIRED",
            "ACTUAL_GAZEBO_TOPIC_TYPE_PUBLISHER_AND_RECEPTION_REQUIRED",
            "CAMERA_MODEL_SPAWN_AND_HEADLESS_RENDERING_UNVERIFIED",
            "SAME_GZ_PARTITION_ROS_DOMAIN_AND_NETWORK_NAMESPACE_REQUIRED",
            "NETWORK_NONE_LOOPBACK_DISCOVERY_REQUIRES_LIVE_VERIFICATION",
            "TIMESTAMP_FRAME_AND_CALIBRATION_PRESERVED_NOT_CERTIFIED",
            "IMAGE_ENCODING_RESOLUTION_RATE_AND_QOS_REQUIRE_RECEIVED_SAMPLES",
            "NATIVE_FILE_VIDEO_AGENT_DELIVERY_NOT_PROVIDED_BY_ROS_BRIDGE",
            "NEW_EXACT_SCOPE_APPROVAL_REQUIRED",
        ],
    }
