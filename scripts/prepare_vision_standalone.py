"""Prepare a blocked source-bound Vision Harness; no Docker, Agent or downloads."""

import argparse
import hashlib
import json
import os
from pathlib import Path

from adaptive_agent_harness.contracts.base import known
from adaptive_agent_harness.contracts.integration import OnboardedAgent
from adaptive_agent_harness.contracts.sensors import SensorProvision, SensorRequirement
from adaptive_agent_harness.contracts.user_incubation import (
    AgentRegistration,
    AgentRegistrationInput,
    HardwareRegistration,
)
from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy
from adaptive_agent_harness.orchestration.user_incubation import (
    create_project,
    generate_harness,
    register_agent,
    register_hardware,
    verify_agent,
)
from adaptive_agent_harness.porting.sensors import ImageFrame, SensorAdapter
from adaptive_agent_harness.porting.vision_dependencies import assess_agent_dependencies
from adaptive_agent_harness.porting.vision_input import VisionFileInputAdapter
from adaptive_agent_harness.porting.vision_packaging import verify_camera_package
from adaptive_agent_harness.porting.vision_results import vision_storage_plan


def prepare(root: Path):
    project = Path.cwd()
    root = root.absolute()
    prior = project / "artifacts/phase16-j-final-vision-probe-20261028"
    live_path = prior / "post-live-diagnostics/final-live-assessment.json"
    live = json.loads(live_path.read_bytes())
    assert live["verdicts"]["VISION_RUNTIME_READY"]
    for row in json.loads((live_path.parent / "evidence-index.json").read_bytes())["files"]:
        assert hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest() == row["sha256"]
    old_root = project / "artifacts/phase16-h-camera-closure-20261027/edge-project"
    original = AgentRegistration.model_validate_json(
        (old_root / "agent-manifest.json").read_bytes()
    )
    verify_agent(original)
    package = project / "artifacts/phase16-j-vision-packaging-20261028/final-package/camera-package"
    verify_camera_package(package)
    image = live["execution"]["image_id"]
    source = Path(original.source_root)
    requirements = (source / "requirements.txt").read_text()
    observations = {}
    for name, key, version in (
        ("opencv-contrib-python", "cv2", live["probe_versions"]["opencv_distribution"]),
        ("numpy", "numpy", live["probe_versions"]["numpy"]),
    ):
        observations[name] = {
            "version": version,
            "evidence": "OCI_IMPORT",
            "image_id": image,
            "python": [3, 12],
            "source_sha256": hashlib.sha256(live_path.read_bytes()).hexdigest(),
            "module": live["imports"][key],
        }
    index_path = (
        project / "artifacts/phase16-i-load-bypass-20261028/virtual-rootfs/rootfs-index.json"
    )
    summary = json.loads((index_path.parent / "summary.json").read_bytes())
    assert hashlib.sha256(index_path.read_bytes()).hexdigest() == summary["index_sha256"]
    index = json.loads(index_path.read_bytes())["entries"]
    for name, version in (("pandas", "3.0.6"), ("matplotlib", "3.11.2")):
        path = f"usr/local/lib/python3.12/dist-packages/{name}-{version}.dist-info/METADATA"
        observations[name] = {
            "version": version,
            "evidence": "STATIC_METADATA",
            "path": path,
            "source_sha256": index[path]["sha256"],
            "index_sha256": summary["index_sha256"],
            "actual_import_version": "UNKNOWN; pandas was rejected by the old strict gate",
        }
    dependencies = assess_agent_dependencies(requirements, observations, image_id=image)
    state_path = create_project(
        project, root / "project", "Real CPU Vision standalone preparation; no execution authority"
    )
    data = original.model_dump(mode="json")
    fields = {k: data[k] for k in AgentRegistrationInput.model_fields if k in data}
    fields.update(
        image={**data["image"], "reference": image},
        argv=[
            "/usr/bin/python3",
            "-B",
            "/opt/agent/src/main.py",
            "--source",
            "/work/input/input.avi",
            "--zones",
            "/opt/agent/data/zones.json",
            "--no-display",
            "--duration",
            "0",
            "--mode",
            "baseline",
            "--output-dir",
            "/work/results",
        ],
        requirements=original.analysis.requirements,
        resource_files=("config.json", "data/zones.json"),
        excluded_directories=original.analysis.source.excluded_directories,
    )
    register_agent(state_path, AgentRegistrationInput.model_validate(fields))
    register_hardware(
        state_path,
        HardwareRegistration.model_validate_json((old_root / "hardware-profile.json").read_bytes()),
    )
    previous = OnboardedAgent.model_validate_json(
        (
            project
            / "artifacts/phase16-d-data-compatibility-20261027/edge-project-final/harness-binding.json"
        ).read_bytes()
    )
    state = generate_harness(state_path, cpu=2, ram_bytes=3 * 1024**3, host=previous.host)
    common = dict(
        kind="IMAGE",
        transport=known("ROS2_READ_ONLY", "SYNTHETIC_FILE_FIXTURE"),
        message_type=known("sensor_msgs/msg/Image", "SYNTHETIC_FILE_FIXTURE"),
        topic=known("/fixture/image", "SYNTHETIC_FILE_FIXTURE"),
        width=known(384, "SYNTHETIC_FILE_FIXTURE"),
        height=known(288, "SYNTHETIC_FILE_FIXTURE"),
        rate_hz=known(30.0, "SYNTHETIC_FILE_FIXTURE"),
        reliability=known("BEST_EFFORT", "SYNTHETIC_FILE_FIXTURE"),
        durability=known("VOLATILE", "SYNTHETIC_FILE_FIXTURE"),
        frame_id=known("fixture_camera", "SYNTHETIC_FILE_FIXTURE"),
        timestamp_source=known("ROS_HEADER", "SYNTHETIC_FILE_FIXTURE"),
        synchronized=known(False, "SYNTHETIC_FILE_FIXTURE"),
    )
    policy = VisionFilePolicy()
    adapter = VisionFileInputAdapter(
        root / "input",
        SensorAdapter(
            SensorRequirement(name="fixture", encoding=known("bgr8", "SYNTHETIC"), **common),
            SensorProvision(
                name="fixture",
                encoding=known("rgb8", "SYNTHETIC"),
                available=known(True, "SYNTHETIC"),
                **common,
            ),
        ),
        policy,
    )
    rgb = bytes([19, 83, 227]) * (384 * 288)
    for n in range(120):
        adapter.offer(
            ImageFrame(
                "/fixture/image",
                "fixture_camera",
                round(n * 1e9 / 30),
                384,
                288,
                "rgb8",
                384 * 3,
                rgb,
            )
        )
        adapter.drain_one()
    sealed = adapter.seal()
    video = root / "input/input.avi"
    digest = hashlib.sha256(video.read_bytes()).hexdigest()
    assert digest == live["AVI"]["AVI_sha256"] and video.stat().st_size == live["AVI"]["AVI_bytes"]
    for path in (root / "input").iterdir():
        path.chmod(0o444)
    (root / "input").chmod(0o555)
    verify_agent(original)
    plan = {
        "status": "BLOCKED_DEPENDENCIES_AND_NEW_EXECUTION_APPROVAL",
        "execution_authority": False,
        "Agent_source_sha256": original.analysis.source.content_sha256,
        "Agent_id": str(state.agent.analysis.agent_id),
        "Harness_id": str(state.harness.specification.harness_id),
        "package": state.harness.package_directory,
        "state_path": str(state_path),
        "argv": state.agent.argv,
        "dependencies": dependencies,
        "input": {
            "path": str(video),
            "sha256": digest,
            "bytes": video.stat().st_size,
            "receipt": sealed,
            "origin": "REGENERATED_USING_EXISTING_ADAPTER; exact prior OCI AVI bytes/hash; not camera data",
        },
        "storage": vision_storage_plan(384, 288, policy),
        "package_blockers": list(state.harness.blockers),
        "support_reuse": str(package),
        "Agent_timeout_seconds_proposed": 60,
        "source_image_Config": "UNACCEPTED; only explicit reviewed entrypoint permitted",
        "Agent_runs": 0,
        "Docker_runs": 0,
        "network_requests": 0,
        "Phase6A": "BLOCKED / INCONCLUSIVE",
    }
    with (root / "standalone-plan.json").open("x") as stream:
        json.dump(plan, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    return plan


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    result = prepare(parser.parse_args().output)
    print(json.dumps({k: result[k] for k in ("status", "Harness_id", "state_path", "Docker_runs")}))
