"""Offline synthetic frames; independent decoder validation is a separate local probe."""

import hashlib
import struct
from dataclasses import replace
from types import SimpleNamespace as N

import pytest
from tests.unit.test_sensor_data import endpoints, image
from tests.unit.test_sensor_discovery import type_support as type_support

from adaptive_agent_harness.contracts.vision_input import VisionFilePolicy, VisionInputEvidence
from adaptive_agent_harness.porting.sensors import SensorAdapter
from adaptive_agent_harness.porting.vision_input import VisionFileInputAdapter


def adapter(tmp_path, **policy):
    req, src = endpoints()
    return VisionFileInputAdapter(
        tmp_path / "capture", SensorAdapter(req, src), VisionFilePolicy(max_frames=3, **policy)
    )


def fill(a):
    for index in range(3):
        assert a.offer(image(stamp_ns=round(index * 1e9 / 30)))
        a.drain_one()


def test_native_video_structure_pixels_and_rate(tmp_path):
    a = adapter(tmp_path)
    fill(a)
    receipt = a.seal()
    output = a.root / "input.avi"
    raw = output.read_bytes()
    assert raw[:4] == b"RIFF" and raw[8:12] == b"AVI "
    assert struct.unpack_from("<I", raw, 4)[0] == len(raw) - 8
    assert struct.unpack_from("<I", raw, raw.index(b"avih") + 8 + 16)[0] == 3
    assert struct.unpack_from("<I", raw, raw.index(b"strh") + 8 + 24)[0] == 30
    at = raw.index(b"movi") + 4
    for _ in range(3):
        assert raw[at : at + 4] == b"00db"
        assert raw[at + 8 : at + 14] == image().data
        at += 16
    assert raw[at : at + 4] == b"idx1"
    assert receipt["video_sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
    assert [r["stamp_ns"] for r in receipt["frames"]] == [0, 33333333, 66666667]
    assert not receipt["agent_input_accepted"] and not receipt["agent_output_verified"]
    assert (output.stat().st_mode & 0o777) == 0o600
    assert (a.root.stat().st_mode & 0o777) == 0o700
    a.cleanup()
    a.cleanup()
    assert not a.root.exists()


def test_queue_backpressure_is_failure_not_success(tmp_path):
    a = adapter(tmp_path, max_queue_frames=1)
    a.offer(image())
    with pytest.raises(ValueError, match="BACKPRESSURE"):
        a.offer(image(stamp_ns=33333333))
    assert a.state == "FAILED" and a.queue_bytes == 6
    with pytest.raises(ValueError, match="NOT_OPEN"):
        a.seal()
    a.cleanup()


def test_explicit_drop_counts_and_timing_gap_prevents_false_cfr(tmp_path):
    a = adapter(tmp_path, max_queue_frames=1, overflow="DROP_NEWEST")
    a.offer(image())
    assert not a.offer(image(stamp_ns=33333333))
    assert a.dropped == 1
    a.drain_one()
    a.offer(image(stamp_ns=66666667))
    with pytest.raises(ValueError, match="CFR_TIMING"):
        a.drain_one()
    a.cleanup()


@pytest.mark.parametrize(
    "change",
    [
        dict(encoding="mono8"),
        dict(frame_id="other"),
        dict(stamp_ns=-1),
        dict(data=b"x"),
        dict(width=4),
    ],
)
def test_metadata_encoding_layout_errors_fail_closed(tmp_path, change):
    a = adapter(tmp_path)
    with pytest.raises(ValueError):
        a.offer(replace(image(), **change))
    assert a.state == "FAILED"
    assert not (a.root / "input.avi").exists()
    a.cleanup()


def test_file_and_memory_limits(tmp_path):
    a = adapter(tmp_path, max_queue_bytes=5)
    with pytest.raises(ValueError, match="BACKPRESSURE"):
        a.offer(image())
    a.cleanup()
    a = adapter(tmp_path, max_storage_bytes=8192)
    a.policy = a.policy.model_copy(update={"max_storage_bytes": 32})
    a.offer(image())
    with pytest.raises(ValueError, match="STORAGE_LIMIT"):
        a.drain_one()
    a.cleanup()


def test_partial_capture_cannot_publish(tmp_path):
    a = adapter(tmp_path)
    a.offer(image())
    with pytest.raises(ValueError, match="INSUFFICIENT_FRAMES"):
        a.seal()
    assert not (a.root / "input.avi").exists()
    a.cleanup()


def test_symlink_or_preexisting_directory_is_never_adopted(tmp_path):
    root = tmp_path / "capture"
    root.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        adapter(tmp_path)
    root.unlink()
    root.mkdir()
    with pytest.raises(FileExistsError):
        adapter(tmp_path)


def test_replaced_file_is_not_deleted_by_cleanup(tmp_path):
    a = adapter(tmp_path)
    p = a.root / "input.part.avi"
    p.unlink()
    p.symlink_to(tmp_path / "foreign")
    with pytest.raises(ValueError, match="FILE_CHANGED"):
        a.cleanup()
    assert p.is_symlink()


def test_receipt_io_failure_keeps_capture_failed(tmp_path, monkeypatch):
    a = adapter(tmp_path)
    fill(a)
    original = a._open

    def broken(name):
        if name == "input.json":
            raise OSError("DISK_FAILURE")
        return original(name)

    monkeypatch.setattr(a, "_open", broken)
    with pytest.raises(OSError, match="DISK_FAILURE"):
        a.seal()
    assert a.state == "FAILED" and not (a.root / "input.avi").exists()
    a.cleanup()


def test_ros_message_and_shutdown(tmp_path):
    a = adapter(tmp_path)
    for n in range(2):
        a.offer_ros(
            "/camera",
            N(
                header=N(frame_id="camera_optical", stamp=N(sec=0, nanosec=n * 33333333)),
                width=2,
                height=1,
                encoding="bgr8",
                step=6,
                data=image().data,
            ),
        )
        a.drain_one()
    a.seal()
    with pytest.raises(ValueError, match="NOT_OPEN"):
        a.offer(image())
    a.cleanup()


def test_evidence_stages_do_not_infer_received_or_accepted():
    evidence = VisionInputEvidence(
        agent_source_sha256="a" * 64, scope="OFFLINE", sensor_declared="b" * 64
    )
    assert evidence.image_received is None and evidence.agent_input_accepted is None
    with pytest.raises(ValueError, match="OUTPUT_REQUIRES_INPUT"):
        VisionInputEvidence(
            agent_source_sha256="a" * 64, scope="LIVE", agent_output_verified="b" * 64
        )


def test_capture_timeout_does_not_prevent_cleanup(tmp_path):
    now = [0.0]
    a = VisionFileInputAdapter(
        tmp_path / "capture", SensorAdapter(*endpoints()), VisionFilePolicy(), clock=lambda: now[0]
    )
    now[0] = 21.0
    with pytest.raises(TimeoutError, match="CAPTURE_TIMEOUT"):
        a.offer(image())
    assert a.state == "FAILED"
    a.cleanup()


def test_frame_limit_and_timestamp_regression(tmp_path):
    a = adapter(tmp_path)
    fill(a)
    with pytest.raises(ValueError, match="FRAME_LIMIT"):
        a.offer(image(stamp_ns=100000000))
    a.cleanup()
    a = adapter(tmp_path)
    a.offer(image())
    with pytest.raises(ValueError, match="TIMESTAMP_NOT_INCREASING"):
        a.offer(image())
    a.cleanup()


def test_native_file_data_fit_uses_existing_engine_without_live_upgrade(tmp_path):
    from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine
    from adaptive_agent_harness.contracts.base import known
    from adaptive_agent_harness.contracts.sensors import DroneDataProfile

    a = adapter(tmp_path)
    fill(a)
    a.seal()
    provision = a.native_file_provision()
    req, _ = endpoints()
    req = req.model_copy(
        update={
            "transport": known("FILE_VIDEO", "Fixture contract"),
            "message_type": known("VIDEO_FILE", "Fixture contract"),
            "timestamp_source": known("CFR_MEDIA", "Fixture contract"),
        }
    )
    result = CompatibilityEngine().assess_data(
        "a" * 64, (req,), DroneDataProfile(sources=(provision,)), {req.name: provision.name}
    )
    assert result.verdict == "DIRECT"  # File contract only; not decoder/Agent execution proof.
    assert any(c.field == "transport" and c.verdict == "DIRECT" for c in result.bindings[0].checks)
    assert result.execution_authority is False
    with (a.root / "input.avi").open("r+b") as stream:
        stream.write(b"EVIL")
    with pytest.raises(ValueError, match="SEALED_FILE_CHANGED"):
        a.native_file_provision()
    a.cleanup()


def test_discovery_routes_received_images_to_file_adapter(tmp_path, type_support):
    from tests.unit.test_sensor_discovery import Node, message

    from adaptive_agent_harness.contracts.base import known
    from adaptive_agent_harness.runtime.sensor_discovery import SensorDiscovery

    req, src = endpoints()
    req = req.model_copy(
        update={"topic": known("/input", "Fixture"), "frame_id": known("camera", "Fixture")}
    )
    src = src.model_copy(
        update={"topic": known("/image", "Fixture"), "frame_id": known("camera", "Fixture")}
    )
    a = VisionFileInputAdapter(tmp_path / "capture", SensorAdapter(req, src), VisionFilePolicy())
    probe = SensorDiscovery(Node(), image_sink=a.offer_ros)
    probe.discover()
    for n in range(2):
        m = message()
        m.header.stamp.nanosec += n * 33333333
        probe.receive("/image", m)
        a.drain_one()
    assert probe.topics["/image"]["adapter_execution"] == "INPUT_QUEUED_NOT_AGENT_ACCEPTED"
    assert not a.seal()["agent_input_accepted"]
    probe.close()
    a.cleanup()


@pytest.mark.parametrize("result", [False, None, "failure"])
def test_discovery_sink_backpressure_and_failure_are_visible(type_support, result):
    from tests.unit.test_sensor_discovery import Node, message

    from adaptive_agent_harness.runtime.sensor_discovery import SensorDiscovery

    def sink(topic, packet):
        if result == "failure":
            raise OSError("WRITER_FAILED")
        return result

    probe = SensorDiscovery(Node(), image_sink=sink)
    probe.discover()
    if result is False:
        probe.receive("/image", message())
        assert probe.topics["/image"]["adapter_execution"] == "INPUT_NOT_QUEUED"
    else:
        with pytest.raises((ValueError, OSError)):
            probe.receive("/image", message())
        assert probe.topics["/image"]["adapter_execution"] == "FAILED"
    probe.close()
