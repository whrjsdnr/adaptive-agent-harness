"""Selected-model and source-bound review gates; no Docker/ROS/Agent execution."""

import hashlib
import json
from pathlib import Path

import pytest
from tests.unit.test_px4_local_runtime_image import local_case as local_case
from tests.unit.test_px4_simulation import simulation_case as simulation_case
from tests.unit.test_simulation_resources import balanced
from tests.unit.test_user_incubation import project as project

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.px4_simulation import PX4SimulationSession
from adaptive_agent_harness.contracts.vision_input import (
    CameraRuntimeBinding,
    VisionFilePolicy,
    VisionInputEvidence,
)
from adaptive_agent_harness.orchestration.user_incubation import (
    load_project,
    prepare_vision_input,
    project_view,
    register_agent,
)
from adaptive_agent_harness.porting.camera_runtime import (
    camera_helper_source,
    camera_supervisor_overlay,
    inspect_camera_runtime,
    verify_camera_resources,
)
from adaptive_agent_harness.runtime.px4_simulation import simulation_environment, verify_support


def test_camera_overlay_enables_rendering_only_in_fresh_support():
    original = Path("tests/fixtures/px4_simulation/supervisor.py").read_bytes()
    overlay = camera_supervisor_overlay(original)
    assert overlay.count(b'"--headless-rendering"') == 1
    assert Path("tests/fixtures/px4_simulation/supervisor.py").read_bytes() == original
    with pytest.raises(ValueError, match="COMMAND_CONTRACT_CHANGED"):
        camera_supervisor_overlay(overlay)


def resources(root):
    files = {
        "models/cam/model.sdf": '<sdf><model name="cam"><link><sensor name="image" type="camera"/></link></model></sdf>',
        "worlds/default.sdf": '<sdf><world name="default"/></sdf>',
        "server.config": "<server_config/>",
        "etc/init.d-posix/airframes/4000_gz_cam": "# existing fixture airframe",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return {p: hashlib.sha256(text.encode()).hexdigest() for p, text in files.items()}


def test_model_selection_preserves_original_assets_and_unknown_topics(tmp_path):
    files = resources(tmp_path)
    records = {"runtime/" + p: {"kind": "regular", "sha256": h} for p, h in files.items()}
    plan = inspect_camera_runtime(tmp_path, records, "cam")
    assert plan["status"] == "OFFLINE_SELECTION_VERIFIED"
    assert plan["camera_declarations"][0]["published"] is None
    assert plan["camera_declarations"][0]["topic"] is None
    assert plan["files_sha256"] == files
    assert plan["cpu_ram_minimum"] is None
    verify_camera_resources(tmp_path, files)
    assert inspect_camera_runtime(tmp_path, records, "unknown")["status"] == "BLOCKED"
    with pytest.raises(ValueError):
        inspect_camera_runtime(tmp_path, records, "../cam")


@pytest.mark.parametrize("fault", ["changed", "symlink", "hardlink"])
def test_resource_mutation_or_link_is_blocked(tmp_path, fault):
    import os

    files = resources(tmp_path)
    path = tmp_path / "server.config"
    if fault == "changed":
        path.write_text("changed")
    else:
        path.unlink()
        source = tmp_path / "other"
        source.write_text("<server_config/>")
        if fault == "symlink":
            path.symlink_to(source)
        else:
            os.link(source, path)
    with pytest.raises(ValueError):
        verify_camera_resources(tmp_path, files)


def test_helper_overlay_only_changes_fresh_selected_scope(tmp_path):
    original = Path("tests/fixtures/px4_simulation/gazebo_cli.cc").read_bytes()
    overlay = camera_helper_source(original, "cam")
    assert b'req.name() != "cam_0"' in overlay
    assert b"req.sdf() !=" in overlay
    assert b"/models/cam/model.sdf" in overlay
    assert b"ListFields" in overlay
    assert Path("tests/fixtures/px4_simulation/gazebo_cli.cc").read_bytes() == original
    with pytest.raises(ValueError, match="CONTRACT_CHANGED"):
        camera_helper_source(overlay, "cam")


def test_camera_scope_environment_and_resource_preflight(simulation_case):
    scope, _, _, _ = simulation_case
    assert "camera_runtime" not in scope.model_dump(mode="json")
    old = content_hash(scope.model_dump(mode="json"))
    scope = balanced(scope)
    root = Path(scope.project_root) / "artifacts/camera-resources"
    root.mkdir()
    helper = b"pinned mock helper, never executed"
    files = resources(root)
    manifest = root / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "records": {
                    "runtime/" + p: {"kind": "regular", "sha256": digest}
                    for p, digest in files.items()
                }
            }
        )
    )
    manifest_hash = hashlib.sha256(manifest.read_bytes()).hexdigest()
    profile = scope.profile.model_copy(
        update={
            "local_runtime": scope.profile.local_runtime.model_copy(
                update={"bundle_manifest_sha256": manifest_hash}
            )
        }
    )
    binding = CameraRuntimeBinding(
        model="cam",
        resource_root=str(root),
        runtime_manifest_path=str(manifest),
        runtime_manifest_sha256=manifest_hash,
        files_sha256=files,
        helper_sha256=hashlib.sha256(helper).hexdigest(),
    )
    support = Path(scope.support_root)
    (support / "gz").write_bytes(helper)
    raw = binding.model_dump_json().encode()
    (support / "camera-runtime.json").write_bytes(raw)
    profile_raw = profile.model_dump_json().encode()
    (support / "px4-profile.json").write_bytes(profile_raw)
    hashes = {
        **scope.support_sha256,
        "gz": binding.helper_sha256,
        "camera-runtime.json": hashlib.sha256(raw).hexdigest(),
        "px4-profile.json": hashlib.sha256(profile_raw).hexdigest(),
    }
    argv = list(scope.specification.argv)
    argv[argv.index("--profile-sha256") + 1] = content_hash(profile.model_dump(mode="json"))
    payload = {
        **scope.model_dump(),
        "profile": profile,
        "camera_runtime": binding,
        "support_sha256": hashes,
        "specification": scope.specification.model_copy(
            update={"support_files": hashes, "argv": tuple(argv)}
        ),
    }
    selected = PX4SimulationSession.model_validate(payload)
    assert content_hash(selected.model_dump(mode="json")) != old
    assert simulation_environment(selected)["PX4_SIM_MODEL"] == "gz_cam"
    verify_support(selected)
    (root / "server.config").write_text("mutated")
    with pytest.raises(ValueError, match="CAMERA_RESOURCE_CHANGED"):
        verify_support(selected)
    with pytest.raises(ValueError, match="CAMERA_SIMULATION_SCOPE"):
        PX4SimulationSession.model_validate(
            {**payload, "camera_runtime": binding.model_copy(update={"helper_sha256": "b" * 64})}
        )


def test_vision_proposal_roundtrips_sqlite_without_live_promotion(project):
    path, request, _, _ = project
    request = request.model_copy(
        update={
            "input_transport": "FILE_CLI",
            "argv": ("/usr/bin/python3", "/opt/agent/app.py", "--source", "/work/input/video.mp4"),
        }
    )
    state = register_agent(path, request)
    evidence = VisionInputEvidence(
        agent_source_sha256=state.agent.analysis.source.content_sha256,
        scope="OFFLINE",
        sensor_declared="a" * 64,
    )
    updated = prepare_vision_input(path, VisionFilePolicy(), evidence)
    restored = load_project(path)
    assert restored == updated
    plan = json.loads(Path(restored.vision_input_plan_path).read_text())
    assert plan["proposed_harness_argv"][-1] == "/work/input/video.avi"
    assert plan["stages"]["image_received"] is None
    assert plan["data_fit"] == "UNKNOWN" and not plan["execution_authority"]
    assert (
        project_view(restored, "/simulation")["data"]["vision_input_plan"]
        == restored.vision_input_plan_path
    )
    with pytest.raises(ValueError, match="SOURCE_MISMATCH"):
        prepare_vision_input(
            path, VisionFilePolicy(), evidence.model_copy(update={"agent_source_sha256": "c" * 64})
        )
