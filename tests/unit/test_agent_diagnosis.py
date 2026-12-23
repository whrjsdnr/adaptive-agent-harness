"""Real static Resolver/Planner/map inspection; no Agent imports or Runtime."""

import hashlib
import json
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.llm.project_chat import ProjectChat, route
from adaptive_agent_harness.llm.tools import CoreTools
from adaptive_agent_harness.orchestration.tui_tasks import TaskHistory
from adaptive_agent_harness.orchestration.user_incubation import create_project
from adaptive_agent_harness.porting.user_world import inspect_world_resources


def grant(review, action=IntegrationAction.TOOL):
    return IntegrationApproval(
        action=action,
        subject_sha256=content_hash(review),
        approved_by="offline fixture",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        status="APPROVED",
    )


@pytest.fixture
def tools(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.py").write_text('raise RuntimeError("NEVER_EXECUTE_AGENT")')
    (source / "requirements.txt").write_text("numpy<2\n")
    (source / "requirements-macos-tested.txt").write_text("numpy==1.26.4\n")
    maps = source / "maps"
    maps.mkdir()
    (maps / "world.sdf").write_text(
        '<sdf version="1.9"><world name="original"><plugin filename="/old/build/libTest.so" name="supplied"/><include><uri>vehicle</uri></include></world></sdf>'
    )
    model = maps / "models/vehicle"
    model.mkdir(parents=True)
    (model / "model.config").write_text("<model><name>vehicle</name><sdf>model.sdf</sdf></model>")
    (model / "model.sdf").write_text(
        '<sdf version="1.9"><model name="vehicle"><link name="body"><sensor name="camera" type="camera"><topic>/original/image</topic></sensor></link></model></sdf>'
    )
    raw = bytearray(64)
    raw[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", raw, 18, 183)
    struct.pack_into("<Q", raw, 32, 64)
    struct.pack_into("<HH", raw, 54, 56, 0)
    (maps / "libTest.so").write_bytes(raw)
    return CoreTools(source, tmp_path / "output")


def test_candidates_reuse_resolver_planner_without_fake_ready(tools):
    r = tools.review("diagnose_adaptation", {})
    out = tools.execute(r, grant(r))
    assert out.status == "BLOCKED" and out.data["evaluation_complete"] is True
    assert out.data["dependency_resolution"]["missing"] == ["LOCK_VERSION_REQUIRED:numpy"]
    assert out.data["conflicts"] == []
    assert out.data["candidate_planner"]["steps"]
    assert out.data["gazebo"]["native_files"][0]["machine"] == 183
    assert out.data["selected_linux_image"] is None
    assert out.data["observed_pins_are_linux_lock"] is False
    assert out.data["platform_constraints"]["target_os"] == "linux"
    assert out.data["platform_constraints"]["runtime_verified"] is False
    assert tools.public_summary(out)["platform_constraints"]["runtime_verified"] is False


def test_exact_package_grant_and_map_revalidation(tools):
    original = (tools.project / "maps/world.sdf").read_bytes()
    review = tools.review("generate_adaptation_artifacts", {})
    assert review["side_effect"] is True and review["execution"] is False
    assert not tools.output.exists()
    with pytest.raises(ValueError, match="APPROVAL_SCOPE_MISMATCH"):
        tools.execute(review, grant(review))
    assert not tools.output.exists()
    out = tools.execute(review, grant(review, IntegrationAction.PACKAGE))
    assert out.status == "GENERATED" and out.data["runtime_ready"] is False
    assert out.data["map_revalidation"]["status"] == "STATIC_RESOURCE_VALIDATED"
    package = Path(out.data["package"])
    static = inspect_world_resources(package / "maps", "world.sdf")
    assert static.compatibility == "UNKNOWN" and static.sensors[0].gazebo_topic == "/original/image"
    assert "model://vehicle" in (package / "maps/world.sdf").read_text()
    assert static.plugins == ("libTest.so",)
    assert (tools.project / "maps/world.sdf").read_bytes() == original
    assert not list(package.rglob("*.so"))
    for name, row in review["files"].items():
        assert hashlib.sha256((package / name).read_bytes()).hexdigest() == row["sha256"]
    with pytest.raises(ValueError, match="OUTPUT_EXISTS"):
        tools.review("generate_adaptation_artifacts", {})


def test_sibling_input_change_invalidates_review(tools):
    review = tools.review("inspect_gazebo_world", {})
    (tools.project / "maps/models/vehicle/model.sdf").write_text("<sdf/>")
    with pytest.raises(ValueError, match="CHANGED"):
        tools.execute(review, grant(review))


def test_plugin_build_candidate_pins_sources_without_compilation_and_detects_change(tools):
    source = tools.project / "maps"
    (source / "CMakeLists.txt").write_text(
        "find_package(gz-sim8 REQUIRED)\nadd_library(Test SHARED Test.cc)\n"
    )
    (source / "Test.cc").write_text("// static source fixture, never compiled\n")
    core = CoreTools(tools.project, tools.output)
    review = core.review("inspect_gazebo_world", {})
    candidate = core.diagnosis().world_report()["plugin_build_candidates"][0]
    assert candidate["plugin_filename"] == "libTest.so"
    assert candidate["declared_packages"] == ["gz-sim8 REQUIRED"]
    assert len(candidate["source_files"]) == 2
    assert candidate["toolchain_artifact_sha256"] is None
    assert candidate["output_plugin_sha256"] is None
    assert not candidate["execution_authority"]
    (source / "Test.cc").write_text("// changed after source-bound review\n")
    with pytest.raises(ValueError, match="CHANGED"):
        core.execute(review, grant(review))


def test_metadata_pin_change_is_not_cached_as_approval(tools):
    review = tools.review("diagnose_adaptation", {})
    (tools.project / "requirements-macos-tested.txt").write_text("numpy==2.1.0")
    with pytest.raises(ValueError, match="CHANGED"):
        tools.execute(review, grant(review))


def test_pins_conflicting_with_source_constraints_are_distinct_from_missing(tools):
    (tools.project / "requirements-macos-tested.txt").write_text("numpy==2.1.0")
    newer = CoreTools(tools.project, tools.output)
    report = newer.diagnosis().report()
    assert report["conflicts"][0]["name"] == "numpy"
    assert report["dependency_resolution"]["missing"]


@pytest.mark.parametrize(
    "value",
    ["model://../escape", "https://example.invalid/world", "../escape", "file:///etc/passwd"],
)
def test_external_and_escaping_model_uris_block_candidate(tools, value):
    path = tools.project / "maps/world.sdf"
    path.write_text(
        f'<sdf version="1.9"><world name="test"><include><uri>{value}</uri></include></world></sdf>'
    )
    newer = CoreTools(tools.project, tools.output)
    diag = newer.diagnosis()
    assert diag.map_error and not diag.files


def test_symlink_and_hardlink_support_are_rejected(tools):
    source = tools.project / "maps"
    (source / "bad.sdf").symlink_to("world.sdf")
    with pytest.raises(ValueError, match="SYMLINK"):
        tools.diagnosis()
    (source / "bad.sdf").unlink()
    import os

    os.link(source / "world.sdf", source / "bad.sdf")
    with pytest.raises(ValueError, match="Hard-linked"):
        tools.diagnosis()


def test_readiness_blocker_does_not_skip_independent_inspection(tools, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    state = create_project(repo, repo / "artifacts/project", "offline diagnosis")
    chat = ProjectChat(state)
    chat.bind_source(tools.project)
    result = chat.turn("Harness 생성하고 Gazebo 실행 준비", lambda _: True)
    rows = {x["tool"]: x for x in result["tools"]}
    assert rows["generate_harness_plan"]["status"] == "BLOCKED"
    assert rows["inspect_runtime_capability"]["status"] == "UNKNOWN"
    assert rows["plan_incubation"]["reason"] == "PREDECESSOR_BLOCKED"
    assert rows["inspect_gazebo_world"]["runtime_ready"] is False
    assert TaskHistory(state).load().tasks[0].status == "BLOCKED"
    assert "generate_adaptation_artifacts" in route("패키징 후보 준비")
    assert "EXECUTE_AGENT" not in json.dumps(result)


def test_new_registry_never_accepts_model_paths_or_shell(tools):
    expected = {
        "inspect_io_adaptation",
        "evaluate_io_adaptation",
        "evaluate_adaptation_campaign",
        "inspect_gazebo_world",
        "diagnose_adaptation",
        "generate_adaptation_artifacts",
        "inspect_hardware",
        "analyze_agent",
        "inspect_requirements",
        "compare_compatibility",
        "generate_harness_plan",
        "inspect_dependencies",
        "plan_container",
        "generate_docker_artifacts",
        "inspect_runtime_capability",
        "inspect_incubation_results",
        "plan_optimization",
        "plan_incubation",
        "generate_incubation_review",
        "inspect_failure",
    }
    assert len(tools.catalog()) == 20
    assert {row["name"] for row in tools.catalog()} == expected
    for name in expected:
        with pytest.raises(ValueError, match="ARGUMENTS_FORBIDDEN"):
            tools.review(name, {"path": "/etc", "command": "sh"})


@pytest.mark.parametrize("model_name", ["wildseed_ground_v2", "unrelated_surface"])
@pytest.mark.parametrize(
    "unsafe_uri",
    [None, "https://example.invalid/texture.png", "model://unrelated_surface/%2e%2e/secret.png"],
)
def test_diagnostic_pbr_variant_never_claims_original_scene_equivalence(
    tools, monkeypatch, model_name, unsafe_uri
):
    import adaptive_agent_harness.porting.agent_diagnosis as module

    maps = tools.project / "maps"
    (maps / "world.sdf").write_text(
        f'<sdf version="1.9"><world name="original"><include><uri>model://{model_name}</uri></include></world></sdf>'
    )
    model = maps / "models" / model_name
    model.mkdir()
    (model / "model.config").write_text("<model><sdf>model.sdf</sdf></model>")
    refs = "".join(
        f"<{tag}>{unsafe_uri if i == 2 and unsafe_uri else f'model://{model_name}/{i}.png'}</{tag}>"
        for i, tag in enumerate(("albedo_map", "normal_map", "roughness_map"))
    )
    (model / "model.sdf").write_text(
        '<sdf version="1.9"><model name="ground"><link name="body"><visual name="v"><geometry><box><size>1 1 1</size></box></geometry><material><pbr><metal>'
        + refs
        + "</metal></pbr></material></visual></link></model></sdf>"
    )
    for i in range(3):
        (model / f"{i}.png").write_bytes(b"inert fixture data" * 70)
    monkeypatch.setattr(module, "MAX_MAP_BYTES", 2500)
    d = CoreTools(tools.project, tools.output).diagnosis()
    report = d.world_report()
    assert report["source_faithful_attempt"]["reason"] == "DIAGNOSIS_PACKAGE_LIMIT"
    assert report["source_faithful_attempt"]["mapping_complete"] is False
    assert report["source_faithful_attempt"]["model_providers"]
    if unsafe_uri:
        assert report["candidate_error"] is not None
        assert not d.files
        assert "<pbr>" in (model / "model.sdf").read_text()
        return
    assert report["candidate_variant"] == "GEOMETRY_DIAGNOSTIC_PBR_FREE_NOT_SCENE_EQUIVALENT"
    assert report["scene_visual_equivalence"] == "NOT_CLAIMED"
    assert report["runtime_scene_approval_required"] is True
    assert d.files and not any(name.endswith(".png") for name in d.files)
    assert all(
        c["source_sha256"] == c["candidate_sha256"] for c in report["geometry_sensor_checks"]
    )
    assert any(c["field"] == "material.pbr" for c in d.changes)
    assert "<pbr>" in (model / "model.sdf").read_text()


def test_model_namespace_asset_and_local_material_rebase(tools):
    maps = tools.project / "maps"
    model = maps / "models/vehicle/model.sdf"
    model.write_text(
        '<sdf version="1.9"><model name="vehicle"><link name="body"><visual name="v"><geometry><mesh><uri>model://group/unit/mesh.glb</uri></mesh></geometry><material><script><name>Gazebo/Grey</name><uri>file://media/materials/scripts/gazebo.material</uri></script></material></visual></link></model></sdf>'
    )
    namespace = maps / "models/group/unit"
    namespace.mkdir(parents=True)
    (namespace / "mesh.glb").write_bytes(b"inert fixture mesh")
    provider = maps / "installed_resources/media/materials/scripts"
    provider.mkdir(parents=True)
    (provider / "gazebo.material").write_text("material Gazebo/Grey {}")
    d = CoreTools(tools.project, tools.output).diagnosis()
    assert d.map_error is None
    assert "maps/models/group/unit/mesh.glb" in d.files
    assert (
        d.files["maps/resources/media/materials/scripts/gazebo.material"][0]
        == (provider / "gazebo.material").read_bytes()
    )
    assert b"../../resources/" in d.files["maps/models/vehicle/model.sdf"][0]
    assert d.world_report()["shader_dependency_resolution"] == "UNKNOWN"


def test_compatibility_summary_uses_nested_backend_verdict(tools):
    from adaptive_agent_harness.contracts.llm import ToolResult

    result = ToolResult(
        tool="compare_compatibility",
        status="STATIC_VERIFIED",
        evidence_sha256="a" * 64,
        data={"report": {"verdict": "FIT"}},
    )
    assert tools.public_summary(result)["compatibility"] == "FIT"
