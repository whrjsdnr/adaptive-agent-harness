"""Synthetic CPU/ROS/Collector contracts; no Agent imports or runtime execution."""

import json
from types import SimpleNamespace as N

import pytest
from tests.unit.test_camera_file_agent import file_agent as file_agent
from tests.unit.test_sensor_data import endpoints, k

from adaptive_agent_harness.contracts.base import known
from adaptive_agent_harness.contracts.vision_input import CameraFileAgent, VisionFilePolicy
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.sensors import SensorAdapter
from adaptive_agent_harness.porting.vision_input import VisionFileInputAdapter
from adaptive_agent_harness.porting.vision_results import collect_camera_file_result
from adaptive_agent_harness.runtime.vision_camera import offer_message


def device_target(target, system, gpu):
    hardware = target.hardware.model_copy(
        update={
            "platform": target.hardware.platform.model_copy(
                update={"os": known(system, "offline fixture")}
            ),
            "gpu_present": known(gpu, "offline fixture"),
        }
    )
    return target.model_copy(update={"hardware": hardware})


@pytest.mark.parametrize(
    "system,gpu,allowed,available,expected",
    [
        ("linux", False, ("cpu",), {"cuda": True, "mps": True, "cpu": True}, "cpu"),
        ("linux", True, ("cuda", "mps", "cpu"), {"cuda": True, "mps": True, "cpu": True}, "cuda"),
        ("darwin", True, ("cuda", "mps", "cpu"), {"cuda": True, "mps": True, "cpu": True}, "mps"),
        ("darwin", True, ("cpu",), {"mps": True, "cpu": True}, "cpu"),
        ("linux", True, ("cuda", "cpu"), {"cuda": None, "cpu": True}, "cpu"),
        ("linux", True, ("cuda",), {"cuda": None, "cpu": True}, None),
        ("linux", False, ("cpu",), {}, None),
        ("unknown", False, ("cpu",), {"cpu": True}, None),
    ],
)
def test_policy_and_hardware_bound_device_fallback(
    target, system, gpu, allowed, available, expected
):
    result = PortingManager().plan_device_configuration(
        device_target(target, system, gpu), allowed_devices=allowed, availability=available
    )
    assert result["selected"] == expected
    assert not result["runtime_verified"] and not result["execution_authority"]


@pytest.mark.parametrize(
    "allowed,available",
    [
        (("cuda", "cuda"), {}),
        (("tpu",), {}),
        (("cpu",), {"cpu": 1}),
        (("cpu",), {"cpu": "true"}),
        (("cpu",), {"unbound": True}),
    ],
)
def test_malformed_policy_is_not_capability(target, allowed, available):
    with pytest.raises(ValueError, match="DEVICE_POLICY_INVALID"):
        PortingManager().plan_device_configuration(
            target, allowed_devices=allowed, availability=available
        )


def message(index):
    stamp = round(index * 1e9 / 30)
    return N(
        header=N(frame_id="camera_optical", stamp=N(sec=stamp // 10**9, nanosec=stamp % 10**9)),
        width=2,
        height=1,
        encoding="rgb8",
        step=6,
        data=bytes([1, 2, 3, 4, 5, 6]),
        is_bigendian=0,
    )


def detection_contract(file_agent):
    data = file_agent.model_dump(mode="json")
    data["record_schema"]["fields"]["detections"] = {"type": "array"}
    data["record_array_schemas"] = {
        "detections": {
            "fields": {
                "class_id": {"type": "integer"},
                "confidence": {"type": "number"},
                "bbox": {"type": "array"},
            }
        }
    }
    return CameraFileAgent.model_validate(data)


def test_fake_ros_capture_file_collector_and_cleanup(file_agent, tmp_path):
    """Production offer_message path, actual byte adapter, synthetic Agent output."""
    req, src = endpoints(encoding=k("rgb8"))
    adapter = VisionFileInputAdapter(
        tmp_path / "capture", SensorAdapter(req, src), VisionFilePolicy()
    )
    contract = detection_contract(file_agent)
    try:
        for i in range(120):
            msg = message(i)
            assert offer_message(adapter, "/camera", msg)
            assert msg.encoding == "rgb8"  # source object unchanged
        sealed = adapter.seal()
        assert len(sealed["frames"]) == 120
        assert sealed["frames"][59]["stamp_ns"] == round(59e9 / 30)
        assert not sealed["agent_input_accepted"]
        output = tmp_path / "output"
        output.mkdir()
        # Explicit fake inference, never label as detection from a real model.
        rows = [
            dict(
                index=59,
                sha256=sealed["frames"][59]["sha256"],
                variant=v,
                wall_ms=5.0,
                detections=[dict(class_id=0, confidence=0.9, bbox=[0, 0, 1, 1])],
            )
            for v in ("baseline", "candidate")
        ]
        document = {
            "records": rows,
            "models": {"model": {"sha256": contract.binding.model_files["model.bin"]}},
        }
        (output / "result.json").write_text(json.dumps(document))
        result = collect_camera_file_result(output, contract, captured_frames=sealed["frames"])
        assert result["records"] == 2 and result["frames_processed"] == 1
        assert not result["agent_execution_verified"] and not result["live_verified"]
        assert result["inference_fps"] is None
        rows[0]["detections"][0]["class_id"] = "not-an-integer"
        (output / "result.json").write_text(json.dumps(document))
        with pytest.raises(ValueError):
            collect_camera_file_result(output, contract, captured_frames=sealed["frames"])
    finally:
        adapter.cleanup()
    assert not adapter.root.exists()


@pytest.mark.parametrize("fault", ["topic", "frame", "stamp", "encoding", "type"])
def test_fake_camera_metadata_rejected(tmp_path, fault):
    req, src = endpoints(encoding=k("rgb8"))
    adapter = VisionFileInputAdapter(
        tmp_path / "capture", SensorAdapter(req, src), VisionFilePolicy()
    )
    msg = message(0)
    topic = "/wrong" if fault == "topic" else "/camera"
    if fault == "frame":
        msg.header.frame_id = "unbound"
    if fault == "stamp":
        msg.header.stamp.nanosec = 10**9
    if fault == "encoding":
        msg.encoding = "bayer_rggb8"
    if fault == "type":
        del msg.step
    try:
        with pytest.raises((ValueError, AttributeError)):
            offer_message(adapter, topic, msg)
    finally:
        adapter.cleanup()
    assert not adapter.root.exists()


def test_nested_schema_requires_bound_array(file_agent):
    data = file_agent.model_dump(mode="json")
    data["record_array_schemas"] = {"unbound": {"fields": {"value": {"type": "number"}}}}
    with pytest.raises(ValueError, match="NESTED_ARRAY"):
        CameraFileAgent.model_validate(data)
    assert "record_array_schemas" not in file_agent.model_dump(mode="json")


def test_linux_dependency_markers_do_not_pull_darwin_packages(agent, target):
    from tests.unit.test_generalized_adaptation import context, metadata

    from adaptive_agent_harness.contracts.profiles import Dependency

    profile = agent.model_copy(
        update={
            "dependencies": (
                Dependency(name="portable", specifier="==1", source="offline fixture"),
            )
        }
    )
    result = PortingManager().assess_agent_adaptation(
        profile,
        target,
        context=context(),
        locks=(b'[[package]]\nname="portable"\nversion="1"\n',),
        metadata=(metadata("portable", ('mac-only; sys_platform == "darwin"',), version="1"),),
    )
    assert result.dependency_result["status"] == "SATISFIABLE"
    assert result.dependency_result["selected_versions"] == {"portable": "1"}
    assert not any(
        edge["active"]
        for edge in result.dependency_result["edges"]
        if "mac-only" in edge["requirement"]
    )


def test_collector_result_reaches_existing_tui_formatter_without_live_promotion(
    file_agent, tmp_path
):
    from tests.unit.test_camera_file_agent import output

    from adaptive_agent_harness.project_console import terminal_text

    # Reuse fixture constructor explicitly; no Agent or native runtime is loaded.
    root, frames, _ = output.__wrapped__(file_agent, tmp_path)
    result = collect_camera_file_result(root, file_agent, captured_frames=frames)
    displayed = json.loads(terminal_text({"scope": "OFFLINE_FIXTURE", "collector": result}))
    assert displayed["scope"] == "OFFLINE_FIXTURE"
    assert displayed["collector"]["live_verified"] is False
    assert displayed["collector"]["agent_execution_verified"] is False
    assert displayed["collector"]["records"] == 2


@pytest.mark.parametrize("selected", [False, True])
def test_reader_checks_selected_contract_before_ros_or_native_import(
    file_agent, monkeypatch, selected
):
    from adaptive_agent_harness.runtime import vision_camera

    value = {"file_agent": file_agent.model_dump(mode="json")} if selected else {}
    monkeypatch.setattr(vision_camera, "binding", lambda: value)
    observed = []

    class StopBeforeNative(Exception):
        pass

    def check(contract):
        observed.append(contract)
        raise StopBeforeNative()

    monkeypatch.setattr(vision_camera, "verify_runtime_versions", check)
    with pytest.raises(StopBeforeNative):
        vision_camera.reader_main()
    assert observed == [file_agent if selected else None]


def test_malformed_reader_contract_cannot_fall_back_to_mog2(monkeypatch):
    from adaptive_agent_harness.runtime import vision_camera

    monkeypatch.setattr(vision_camera, "binding", lambda: {"file_agent": {}})
    monkeypatch.setattr(
        vision_camera,
        "verify_runtime_versions",
        lambda *_: pytest.fail("Malformed selection cannot reach native probes"),
    )
    with pytest.raises(ValueError):
        vision_camera.reader_main()
