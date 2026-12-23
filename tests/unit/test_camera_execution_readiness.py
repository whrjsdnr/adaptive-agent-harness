"""Offline execution proposals cannot manufacture image acceptance or sensor data."""

import copy
import hashlib
import os

import pytest

from adaptive_agent_harness.porting import bridge_integration as bridge
from adaptive_agent_harness.porting.camera_runtime import bridge_camera_execution_plan


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    helper = tmp_path / "gz-camera"
    helper.write_bytes(b"fixed fixture ELF metadata only")
    helper.chmod(0o555)
    monkeypatch.setattr(bridge, "HELPER_SHA256", hashlib.sha256(helper.read_bytes()).hexdigest())
    base = {
        "Id": "sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b",
        "RootFS": {"Layers": [str(n) for n in range(14)]},
        "Config": {"Cmd": ["base"]},
    }
    source = {
        "Id": "sha256:618db741d62c9415c5d071ef90dde123cfdf0a05a691f3d20bd84731eb2331bc",
        "Architecture": "amd64",
        "Os": "linux",
        "RootFS": {"Layers": base["RootFS"]["Layers"] + ["installed"]},
        "Config": {"Cmd": ["installer"], "Entrypoint": ["/usr/bin/python3"]},
    }
    abi = {
        "mode": "abi",
        "loader": "PASS",
        "help_exit_code": 0,
        "RMW_and_Image_CameraInfo": "rmw_fastrtps_cpp",
        "installed_status_sha256": "a" * 64,
        "libraries": [{"ELF_DT_NEEDED": "ELF64 X86-64", "ldd": "libc => /lib/libc"}],
        "LD_LIBRARY_PATH": "/opt/ros/jazzy/lib",
    }
    camera = {
        "model": "x500_mono_cam",
        "status": "OFFLINE_SELECTION_VERIFIED",
        "blockers": [],
        "camera_declarations": [{"type": "camera", "topic": None}],
    }
    return [source, base, abi, "a" * 64, camera, helper]


def test_proposal_preserves_config_and_unknown_topics(evidence):
    prior = copy.deepcopy(evidence[:5])
    plan = bridge_camera_execution_plan(*evidence)
    assert evidence[:5] == prior
    assert not plan["execution_authority"]
    assert not plan["original_image_config_accepted"]
    assert plan["bridge"]["proposed_argv"] is None
    assert plan["data_fit"] == "UNKNOWN"
    assert plan["data_stages"]["ROS2_IMAGE_RECEIVED"] == "NOT_TESTED"
    assert plan["storage"]["fits"]
    assert plan["storage"]["total_reserved_bytes"] <= 64 * 1024**2
    assert plan["runtime_override"]["supervisor_argv"] is None


def test_proposed_remap_is_one_way_without_observation_claim(evidence):
    plan = bridge_camera_execution_plan(
        *evidence, gazebo_image_topic="/camera/image", gazebo_info_topic="/camera/info"
    )
    argv = plan["bridge"]["proposed_argv"]
    assert "/camera/image@sensor_msgs/msg/Image[gz.msgs.Image" in argv
    assert "/camera/info@sensor_msgs/msg/CameraInfo[gz.msgs.CameraInfo" in argv
    assert "/camera/image:=/aah/camera/image" in argv
    assert all(not row["observed"] for row in plan["bridge"]["mappings"])
    assert plan["data_fit"] == "UNKNOWN"


@pytest.mark.parametrize("topic", ["../escape", "/image@type", "/image[topic", "/x;cmd", "/x\ny"])
def test_untrusted_topic_cannot_inject_mapping(evidence, topic):
    with pytest.raises(ValueError, match="TOPIC_INVALID"):
        bridge_camera_execution_plan(*evidence, gazebo_image_topic=topic)


@pytest.mark.parametrize("fault", ["identity", "lineage", "abi", "model", "helper", "hardlink"])
def test_unqualified_input_blocks_readiness(evidence, fault):
    if fault == "identity":
        evidence[0]["Id"] = "sha256:" + "f" * 64
    elif fault == "lineage":
        evidence[0]["RootFS"]["Layers"][0] = "different"
    elif fault == "abi":
        evidence[2]["loader"] = "UNKNOWN"
    elif fault == "model":
        evidence[4]["model"] = "x500_depth"
    elif fault == "helper":
        evidence[5].chmod(0o755)
    else:
        os.link(evidence[5], evidence[5].with_suffix(".duplicate"))
    with pytest.raises(ValueError):
        bridge_camera_execution_plan(*evidence)
