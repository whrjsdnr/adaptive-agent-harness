"""User-owned world safety and existing Core/Adapter/TUI integration; no runtime."""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.contracts.simulator import (
    SimulatorCapability,
    SimulatorOperation,
    SimulatorResponse,
)
from adaptive_agent_harness.contracts.user_world import (
    GazeboWorldCapabilities,
    SimulationTopicBinding,
    UserWorldHarnessPlan,
)
from adaptive_agent_harness.porting.simulator import SimulatorAdapter
from adaptive_agent_harness.porting.user_world import (
    WorldValidationError,
    discover_user_worlds,
    inspect_user_world,
    maps_directory,
    plan_user_world,
    revalidate_user_world,
    world_plan_progress,
)

WORLD = """<sdf version="1.10"><world name="user-world"><model name="sensor">
<link name="body"><sensor name="camera" type="camera"><topic>/camera</topic></sensor>
</link></model></world></sdf>"""


@pytest.fixture
def project(tmp_path):
    (tmp_path / "maps").mkdir()
    (tmp_path / "maps/user.sdf").write_text(WORLD)
    return tmp_path


@pytest.fixture
def caps():
    return GazeboWorldCapabilities(sdf_versions=("1.10",), runtime_manifest_sha256="a" * 64)


@pytest.fixture
def context(container_inputs, caps):
    agent, target, host, _, request = container_inputs
    return dict(
        capabilities=caps,
        agent=agent,
        target=target,
        host=host,
        request=request,
        benchmark=BaselinePlan(input_sha256="b" * 64, timeout_seconds=30),
        topic_bindings=(
            SimulationTopicBinding(
                gazebo_topic="/camera",
                ros_topic="/sensor/camera",
                ros_type="sensor_msgs/msg/Image",
                type_compatibility="DECLARED",
            ),
        ),
    )


def test_discovery_is_readonly_and_directory_creation_is_explicit(tmp_path):
    with pytest.raises(WorldValidationError, match="MAPS_DIRECTORY_MISSING"):
        discover_user_worlds(tmp_path)
    assert not (tmp_path / "maps").exists()
    root = maps_directory(tmp_path, create=True)
    assert root.stat().st_mode & 0o777 == 0o700
    assert list(root.iterdir()) == []
    assert maps_directory(tmp_path, create=True) == root


def test_user_map_and_sensor_inspection_never_rewrites_world(project, caps):
    path = project / "maps/user.sdf"
    before = path.read_bytes()
    assert discover_user_worlds(project) == ("user.sdf",)
    r = inspect_user_world(project, "user.sdf", caps)
    assert r.world_name == "user-world" and r.compatibility == "DECLARED_SUPPORTED"
    assert r.sensors[0].gazebo_topic == "/camera"
    assert r.resources[0].sha256 == hashlib.sha256(before).hexdigest()
    assert r.execution_authority is False
    assert "SDF_SCHEMA_RUNTIME_VALIDATION_REQUIRED" in r.unknowns
    revalidate_user_world(project, r)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "text,code",
    [
        ("<sdf>", "WORLD_XML_INVALID"),
        (
            '<!DOCTYPE sdf [<!ENTITY x "abc">]><sdf version="1.10"><world name="x"/></sdf>',
            "WORLD_XML_DECLARATION_FORBIDDEN",
        ),
        ("<not-sdf/>", "WORLD_SDF_ROOT_OR_VERSION_INVALID"),
        ('<sdf version="99.0"><world name="x"/></sdf>', "WORLD_SDF_VERSION_UNSUPPORTED"),
        (
            '<sdf version="1.10"><world name="a"/><world name="b"/></sdf>',
            "WORLD_SDF_CONTENT_UNSUPPORTED",
        ),
        (
            '<sdf version="1.10"><world name="a"><include><uri/></include></world></sdf>',
            "WORLD_EMPTY_RESOURCE_URI",
        ),
    ],
)
def test_bad_xml_or_unsupported_schema_fails_closed(project, caps, text, code):
    (project / "maps/user.sdf").write_text(text)
    with pytest.raises(WorldValidationError, match=code):
        inspect_user_world(project, "user.sdf", caps)


@pytest.mark.parametrize(
    "uri,code",
    [
        ("https://fuel.example/model", "WORLD_EXTERNAL_RESOURCE_FORBIDDEN"),
        ("file:///etc/passwd", "WORLD_EXTERNAL_RESOURCE_FORBIDDEN"),
        ("package://robot/model", "WORLD_EXTERNAL_RESOURCE_FORBIDDEN"),
        ("../../outside", "WORLD_RESOURCE_MISSING_OR_LINK_CYCLE|WORLD_PATH_ESCAPE"),
        ("model://missing", "WORLD_RESOURCE_MISSING_OR_LINK_CYCLE"),
    ],
)
def test_remote_missing_and_escaping_resources_are_blocked(project, caps, uri, code):
    (project / "maps/user.sdf").write_text(
        f'<sdf version="1.10"><world name="w"><include><uri>{uri}</uri></include></world></sdf>'
    )
    with pytest.raises(WorldValidationError, match=code):
        inspect_user_world(project, "user.sdf", caps)


def test_local_model_closure_repeated_includes_and_tampering(project, caps):
    model = project / "maps/models/tree"
    model.mkdir(parents=True)
    (model / "model.config").write_text('<model><sdf version="1.10">model.sdf</sdf></model>')
    (model / "model.sdf").write_text(
        '<sdf version="1.10"><model name="tree"><link name="l"><visual name="v"><geometry><mesh><uri>mesh.bin</uri></mesh></geometry></visual></link></model></sdf>'
    )
    (model / "mesh.bin").write_bytes(b"inert local mesh fixture")
    (project / "maps/user.sdf").write_text(
        '<sdf version="1.10"><world name="w"><include><uri>model://tree</uri></include><include><uri>model://tree</uri></include></world></sdf>'
    )
    r = inspect_user_world(project, "user.sdf", caps)
    assert len(r.resources) == 4
    (model / "mesh.bin").write_bytes(b"changed")
    with pytest.raises(WorldValidationError, match="WORLD_INPUT_CHANGED"):
        revalidate_user_world(project, r)


def test_include_cycle_is_blocked(project, caps):
    model = project / "maps/model.sdf"
    model.write_text(
        '<sdf version="1.10"><model name="m"><include><uri>model.sdf</uri></include></model></sdf>'
    )
    (project / "maps/user.sdf").write_text(
        '<sdf version="1.10"><world name="w"><include><uri>model.sdf</uri></include></world></sdf>'
    )
    with pytest.raises(WorldValidationError, match="WORLD_INCLUDE_CYCLE"):
        inspect_user_world(project, "user.sdf", caps)


def test_internal_symlink_allowed_external_cycle_and_retarget_blocked(project, caps):
    maps = project / "maps"
    (maps / "alias.sdf").symlink_to("user.sdf")
    r = inspect_user_world(project, "alias.sdf", caps)
    assert r.symlinks == {"alias.sdf": "user.sdf"}
    (project / "outside.sdf").write_text(WORLD)
    (maps / "alias.sdf").unlink()
    (maps / "alias.sdf").symlink_to("../outside.sdf")
    with pytest.raises(WorldValidationError, match="WORLD_SYMLINK_ESCAPE"):
        revalidate_user_world(project, r)
    (maps / "loop.sdf").symlink_to("loop.sdf")
    with pytest.raises(WorldValidationError, match="WORLD_RESOURCE_MISSING_OR_LINK_CYCLE"):
        inspect_user_world(project, "loop.sdf", caps)


def test_hardlink_is_blocked(project, caps):
    import os

    os.link(project / "maps/user.sdf", project / "maps/hard.sdf")
    with pytest.raises(WorldValidationError, match="WORLD_UNSAFE_OR_OVERSIZED_RESOURCE"):
        inspect_user_world(project, "hard.sdf", caps)


def test_plugins_are_only_data_and_missing_dependencies_block(project, caps):
    (project / "maps/user.sdf").write_text(
        WORLD.replace("</world>", '<plugin filename="unknown-plugin" name="p"/></world>')
    )
    r = inspect_user_world(project, "user.sdf", caps)
    assert r.plugins == ("unknown-plugin",)
    strict = caps.model_copy(update={"plugin_filenames": ("locked-plugin",)})
    with pytest.raises(WorldValidationError, match="WORLD_PLUGIN_UNAVAILABLE"):
        inspect_user_world(project, "user.sdf", strict)


def test_existing_core_generator_and_resource_limits_are_reused(project, context):
    plan = plan_user_world(project, "user.sdf", **context)
    assert plan.specification.compatibility.verdict.value == "FIT"
    assert plan.requested_limits["cpu_cores"] == context["request"].resource_limits.cpu_cores
    assert plan.resource_enforcement == "NOT_OBSERVED"
    assert plan.execution_authority is False
    assert "OS_ARCH_NOT_EMULATED" in plan.limitations
    assert world_plan_progress(plan)["agent_benchmark"] == "NOT_STARTED"
    assert UserWorldHarnessPlan.model_validate_json(plan.model_dump_json()) == plan
    request = context["request"].model_copy(
        update={"resource_limits": ResourceLimits(cpu_cores=1000, ram_bytes=1024)}
    )
    with pytest.raises(ValueError, match="RESOURCE_CONSTRAINT"):
        plan_user_world(project, "user.sdf", **{**context, "request": request})


def test_unknown_runtime_and_wrong_topic_are_blocked(project, context):
    p = plan_user_world(
        project,
        "user.sdf",
        **{
            **context,
            "capabilities": GazeboWorldCapabilities(),
            "topic_bindings": (
                SimulationTopicBinding(
                    gazebo_topic="/missing", ros_topic="/sensor", ros_type="sensor_msgs/msg/Image"
                ),
            ),
        },
    )
    assert p.status == "BLOCKED"
    assert "GAZEBO_RUNTIME_CAPABILITIES_REQUIRED" in p.blockers
    assert any(b.startswith("SENSOR_TOPIC_NOT_DECLARED") for b in p.blockers)
    assert any(b.startswith("ROS_BRIDGE_TYPE_UNKNOWN") for b in p.blockers)


def approval(plan, **updates):
    return IntegrationApproval.model_validate(
        {
            "action": IntegrationAction.EXECUTE,
            "subject_sha256": content_hash(plan.model_dump(mode="json")),
            "approved_by": "MOCK ONLY",
            "expires_at": datetime.now(UTC) + timedelta(minutes=1),
            "status": "APPROVED",
            **updates,
        }
    )


class WorldMock(SimulatorAdapter):
    def __init__(self):
        self.calls = []
        super().__init__(
            SimulatorCapability(
                simulator_name="MOCK_GAZEBO_ROS2_PX4",
                adapter_version="1",
                operations={SimulatorOperation.LOAD_WORLD: known(True, "mock contract")},
            )
        )

    def _perform(self, operation, payload):
        self.calls.append(payload)
        return SimulatorResponse(
            operation=operation,
            status="OK",
            evidence="SIMULATED",
            payload={"world_plan_sha256": payload["world_plan_sha256"]},
        )


def test_adapter_approval_and_porting_boundary(project, context):
    from adaptive_agent_harness.porting.manager import PortingManager

    adapter = WorldMock()
    plan = adapter.prepare_world(project, "user.sdf", **context)
    manager = PortingManager(simulator=adapter)
    assert manager.invoke_simulator(SimulatorOperation.LOAD_WORLD, {}).status == "ERROR"
    assert not adapter.calls
    for kwargs in [
        {"status": "REQUESTED"},
        {"subject_sha256": "f" * 64},
        {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
    ]:
        with pytest.raises(ValueError, match="INTEGRATION_APPROVAL"):
            adapter.load_user_world(project, plan, approval(plan, **kwargs))
    result = adapter.load_user_world(project, plan, approval(plan))
    assert result.evidence == "SIMULATED" and len(adapter.calls) == 1
    (project / "maps/user.sdf").write_text(WORLD.replace("user-world", "tampered"))
    with pytest.raises(WorldValidationError, match="WORLD_INPUT_CHANGED"):
        adapter.load_user_world(project, plan, approval(plan))
    assert len(adapter.calls) == 1


def test_world_plan_hash_and_duplicate_binding_fail(project, context):
    p = plan_user_world(project, "user.sdf", **context)
    with pytest.raises(ValidationError, match="WORLD_PLAN_HASH_MISMATCH"):
        UserWorldHarnessPlan.model_validate({**p.model_dump(), "world_sha256": "e" * 64})
    with pytest.raises(ValidationError, match="WORLD_DUPLICATE_ROS_BINDING"):
        plan_user_world(
            project, "user.sdf", **{**context, "topic_bindings": context["topic_bindings"] * 2}
        )


def test_tui_lists_and_selects_user_world_without_execution(
    container_inputs, tmp_path, monkeypatch, capsys
):
    from adaptive_agent_harness.cli import main

    agent = container_inputs[0]
    root = Path(agent.source.root)
    (root / "maps").mkdir()
    (root / "maps/user.sdf").write_text(WORLD)
    before = (root / "maps/user.sdf").read_bytes()
    output = tmp_path / "chat-output"
    output.mkdir(mode=0o700)

    def approve(review, action):
        return IntegrationApproval(
            action=action,
            subject_sha256=content_hash(review),
            approved_by="MOCK ONLY",
            status="APPROVED",
            expires_at=datetime.now(UTC) + timedelta(minutes=1),
        )

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.console_approval", approve)
    commands = iter(["/maps", "/world user.sdf", "/quit"])
    monkeypatch.setattr("builtins.input", lambda *args: next(commands))
    assert main(["chat", "--project", str(root), "--output", str(output)]) == 0
    text = capsys.readouterr().out
    assert '"selected_world": "user.sdf"' in text
    assert '"simulation_connection": "NOT_STARTED"' in text
    assert (root / "maps/user.sdf").read_bytes() == before


def test_map_preparation_denial_does_not_create_folder(
    container_inputs, tmp_path, monkeypatch, capsys
):
    from adaptive_agent_harness.cli import main

    root = Path(container_inputs[0].source.root)
    output = tmp_path / "chat-output"
    output.mkdir(mode=0o700)

    def approve(review, action):
        if review.get("operation") == "PREPARE_USER_MAPS_DIRECTORY":
            return None
        return IntegrationApproval(
            action=action,
            subject_sha256=content_hash(review),
            approved_by="MOCK ONLY",
            status="APPROVED",
            expires_at=datetime.now(UTC) + timedelta(minutes=1),
        )

    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("adaptive_agent_harness.interactive_cli.console_approval", approve)
    commands = iter(["/maps-init", "/quit"])
    monkeypatch.setattr("builtins.input", lambda *args: next(commands))
    assert main(["chat", "--project", str(root), "--output", str(output)]) == 0
    assert "MAPS_PREPARATION_DENIED" in capsys.readouterr().out
    assert not (root / "maps").exists()
