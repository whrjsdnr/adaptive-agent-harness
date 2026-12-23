"""Real byte transformations on synthetic frames; no sensor/ROS/Agent Live claims."""

from dataclasses import replace

import pytest

from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine
from adaptive_agent_harness.contracts.base import Fact, known
from adaptive_agent_harness.contracts.sensors import (
    DroneDataProfile,
    SensorProvision,
    SensorRequirement,
)
from adaptive_agent_harness.porting.sensors import (
    CameraInfoFrame,
    ImageFrame,
    SensorAdapter,
    Vector3Frame,
)


def k(v):
    return known(v, "Synthetic offline test, not hardware observation")


def endpoints(**changes):
    fields = dict(
        kind="IMAGE",
        transport=k("ROS2_READ_ONLY"),
        message_type=k("sensor_msgs/msg/Image"),
        topic=k("/camera"),
        encoding=k("bgr8"),
        width=k(2),
        height=k(1),
        rate_hz=k(30.0),
        reliability=k("BEST_EFFORT"),
        durability=k("VOLATILE"),
        frame_id=k("camera_optical"),
        timestamp_source=k("ROS_HEADER"),
        synchronized=k(False),
    )
    req = SensorRequirement(name="vision", **fields)
    fields.update(changes)
    src = SensorProvision(name="camera", available=k(True), **fields)
    return req, src


def assess(req, src):
    return CompatibilityEngine().assess_data(
        "a" * 64, (req,), DroneDataProfile(sources=(src,)), {req.name: src.name}
    )


def image(**changes):
    return replace(
        ImageFrame("/camera", "camera_optical", 0, 2, 1, "bgr8", 6, b"\x01\x02\x03\x04\x05\x06"),
        **changes,
    )


def test_direct_preserves_bytes_and_timestamp_without_claiming_reception():
    req, src = endpoints()
    report = assess(req, src)
    assert report.verdict == "DIRECT"
    assert report.bindings[0].adapter_execution_verified is False
    actual = SensorAdapter(req, src).adapt(image())
    assert actual == image()


def test_rgb_bgr_remap_and_padding():
    req, src = endpoints(encoding=k("rgb8"), topic=k("/raw"))
    adapter = SensorAdapter(req, src)
    out = adapter.adapt(
        image(topic="/raw", encoding="rgb8", step=8, data=b"\x01\x02\x03\x04\x05\x06xx")
    )
    assert out.topic == "/camera" and out.encoding == "bgr8"
    assert out.data == b"\x03\x02\x01\x06\x05\x04"
    assert out.stamp_ns == 0


def test_resize_only_when_explicitly_allowed():
    req, src = endpoints(width=k(4))
    assert assess(req, src).verdict == "INCOMPATIBLE"
    req = req.model_copy(update={"allow_resize": True})
    adapter = SensorAdapter(req, src)
    out = adapter.adapt(image(width=4, step=12, data=bytes(range(12))))
    assert out.data == bytes([0, 1, 2, 6, 7, 8]) and out.width == 2


@pytest.mark.parametrize(
    "field,value,verdict",
    [
        ("rate_hz", k(15.0), "INCOMPATIBLE"),
        ("available", k(False), "INCOMPATIBLE"),
        ("available", Fact(), "UNKNOWN"),
        ("message_type", k("std_msgs/msg/String"), "INCOMPATIBLE"),
        ("encoding", k("bayer_rggb8"), "INCOMPATIBLE"),
        ("timestamp_source", Fact(), "UNKNOWN"),
        ("frame_id", Fact(), "UNKNOWN"),
        ("reliability", Fact(), "UNKNOWN"),
    ],
)
def test_missing_mismatched_and_unknown_fields(field, value, verdict):
    req, src = endpoints()
    src = src.model_copy(update={field: value})
    assert assess(req, src).verdict == verdict
    with pytest.raises(ValueError, match="CONTRACT_NOT_READY"):
        SensorAdapter(req, src)


def test_qos_offered_requested_is_directional():
    req, src = endpoints()
    req = req.model_copy(update={"reliability": k("RELIABLE")})
    assert assess(req, src).verdict == "INCOMPATIBLE"
    src = src.model_copy(update={"reliability": k("RELIABLE")})
    assert assess(req, src).verdict == "DIRECT"
    req = req.model_copy(update={"reliability": k("BEST_EFFORT")})
    assert assess(req, src).verdict == "DIRECT"
    req = req.model_copy(update={"durability": k("TRANSIENT_LOCAL")})
    assert assess(req, src).verdict == "INCOMPATIBLE"


def test_missing_sensor_needs_complete_inventory_to_establish_absence():
    req, _ = endpoints()
    engine = CompatibilityEngine()
    assert engine.assess_data("a" * 64, (req,), DroneDataProfile(), {}).verdict == "UNKNOWN"
    assert (
        engine.assess_data(
            "a" * 64, (req,), DroneDataProfile(inventory_complete=k(True)), {}
        ).verdict
        == "INCOMPATIBLE"
    )
    optional = req.model_copy(update={"required": False})
    assert (
        engine.assess_data(
            "a" * 64,
            (req, optional.model_copy(update={"name": "optional"})),
            DroneDataProfile(),
            {},
        ).verdict
        == "UNKNOWN"
    )


def test_topic_declaration_or_sensor_name_does_not_prove_availability():
    req, src = endpoints()
    assert (
        assess(req, src.model_copy(update={"available": Fact(), "sensor": k("camera")})).verdict
        == "UNKNOWN"
    )


def test_file_cli_cannot_become_ros_by_image_encoding_conversion():
    req, src = endpoints()
    req = req.model_copy(update={"transport": k("FILE_VIDEO"), "message_type": k("VIDEO_FILE")})
    assert assess(req, src).verdict == "INCOMPATIBLE"


def test_calibration_required_and_calibrated_resize_rejected():
    req, src = endpoints()
    req = req.model_copy(update={"calibration_required": True})
    assert assess(req, src).verdict == "UNKNOWN"
    assert assess(req, src.model_copy(update={"calibration": k(False)})).verdict == "INCOMPATIBLE"
    src = src.model_copy(update={"calibration": k(True)})
    adapter = SensorAdapter(req, src)
    with pytest.raises(ValueError, match="CALIBRATION_REQUIRED"):
        adapter.adapt(image())
    calibration = CameraInfoFrame(
        "/info", "camera_optical", 0, 2, 1, (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    )
    assert adapter.adapt(image(), calibration).data == image().data
    req = req.model_copy(update={"allow_resize": True})
    assert assess(req, src.model_copy(update={"width": k(4)})).verdict == "INCOMPATIBLE"


def test_throttle_uses_header_time_preserves_time_and_reports_intentional_drops():
    req, src = endpoints(rate_hz=k(60.0))
    req = req.model_copy(update={"allow_throttle": True})
    adapter = SensorAdapter(req, src)
    assert adapter.adapt(image()) is not None
    assert adapter.adapt(image(stamp_ns=16_666_667)) is None
    out = adapter.adapt(image(stamp_ns=33_333_334))
    assert out.stamp_ns == 33_333_334
    assert (adapter.received, adapter.emitted, adapter.throttled) == (3, 2, 1)
    with pytest.raises(ValueError, match="TIMESTAMP_NOT_INCREASING"):
        adapter.adapt(image(stamp_ns=33_333_334))


@pytest.mark.parametrize(
    "bad",
    [image(step=5), image(data=b"x"), image(stamp_ns=-1), image(topic="/other"), image(width=3)],
)
def test_adapter_errors_do_not_emit_or_advance_counters(bad):
    adapter = SensorAdapter(*endpoints())
    with pytest.raises(ValueError):
        adapter.adapt(bad)
    assert adapter.emitted == 0 and adapter.last_seen_ns is None


def test_compressed_passthrough_is_opaque_and_never_claims_decode():
    req, src = endpoints(message_type=k("sensor_msgs/msg/CompressedImage"), encoding=k("jpeg"))
    req = req.model_copy(update={"message_type": src.message_type, "encoding": src.encoding})
    out = SensorAdapter(req, src).adapt(
        image(
            message_type="sensor_msgs/msg/CompressedImage", encoding="jpeg", data=b"opaque", step=0
        )
    )
    assert out.data == b"opaque"
    req = req.model_copy(update={"encoding": k("bgr8")})
    assert assess(req, src).verdict == "INCOMPATIBLE"


def test_camera_info_and_invalid_calibration():
    req, src = endpoints(kind="CAMERA_INFO", message_type=k("sensor_msgs/msg/CameraInfo"))
    # Both ends describe CameraInfo, not pixels.
    req = req.model_copy(
        update={"kind": "CAMERA_INFO", "message_type": k("sensor_msgs/msg/CameraInfo")}
    )
    msg = CameraInfoFrame(
        "/camera", "camera_optical", 0, 2, 1, (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    )
    assert SensorAdapter(req, src).adapt(msg) == msg
    with pytest.raises(ValueError, match="CALIBRATION"):
        SensorAdapter(req, src).adapt(replace(msg, k=(0.0,) * 9))


def test_vector_ned_enu_is_involution_not_attitude_or_unit_conversion():
    req, src = endpoints(
        kind="VECTOR3",
        message_type=k("geometry_msgs/msg/Vector3Stamped"),
        coordinate_system=k("NED"),
        units=k("m"),
    )
    req = req.model_copy(
        update={
            "kind": "VECTOR3",
            "message_type": src.message_type,
            "coordinate_system": k("ENU"),
            "units": k("m"),
            "allow_ned_enu": True,
        }
    )
    msg = Vector3Frame("/camera", "camera_optical", 0, (1.0, 2.0, -3.0))
    assert SensorAdapter(req, src).adapt(msg).xyz == (2.0, 1.0, 3.0)
    assert assess(req, src.model_copy(update={"units": k("cm")})).verdict == "INCOMPATIBLE"


def test_bindings_reject_duplicates_and_unknown_sources():
    req, src = endpoints()
    with pytest.raises(ValueError):
        CompatibilityEngine().assess_data(
            "a" * 64, (req, req), DroneDataProfile(sources=(src,)), {}
        )
    with pytest.raises(ValueError):
        CompatibilityEngine().assess_data(
            "a" * 64, (req,), DroneDataProfile(), {req.name: "absent"}
        )


def test_ros_image_shaped_message_preserves_header_and_original():
    from types import SimpleNamespace as N

    req, src = endpoints(encoding=k("rgb8"))
    msg = N(
        header=N(frame_id="camera_optical", stamp=N(sec=1, nanosec=3)),
        width=2,
        height=1,
        encoding="rgb8",
        step=6,
        data=bytes([1, 2, 3, 4, 5, 6]),
        is_bigendian=0,
    )
    topic, out = SensorAdapter(req, src).adapt_ros_message("/camera", msg)
    assert out.header.stamp.nanosec == 3 and out.header.stamp.sec == 1
    assert out.encoding == "bgr8" and msg.encoding == "rgb8"
    assert out.data == bytes([3, 2, 1, 6, 5, 4]) and topic == "/camera"
    msg.header.stamp.nanosec = 10**9
    with pytest.raises(ValueError, match="TIMESTAMP"):
        SensorAdapter(req, src).adapt_ros_message("/camera", msg)


def test_camera_info_ros_passthrough_keeps_projection_roi_and_distortion():
    from types import SimpleNamespace as N

    req, src = endpoints(kind="CAMERA_INFO", message_type=k("sensor_msgs/msg/CameraInfo"))
    req = req.model_copy(update={"kind": "CAMERA_INFO", "message_type": src.message_type})
    msg = N(
        header=N(frame_id="camera_optical", stamp=N(sec=1, nanosec=0)),
        width=2,
        height=1,
        k=[1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
        d=[0.1, 0.2],
        p=list(range(12)),
        roi=N(x_offset=5),
        distortion_model="plumb_bob",
    )
    _, out = SensorAdapter(req, src).adapt_ros_message("/camera", msg)
    assert out.p == msg.p and out.roi.x_offset == 5 and out.distortion_model == msg.distortion_model
    assert out is not msg and out.d == msg.d


def test_compressed_resize_and_unvalidated_model_copy_cannot_reach_transform():
    req, src = endpoints(
        message_type=k("sensor_msgs/msg/CompressedImage"), encoding=k("jpeg"), width=k(4)
    )
    req = req.model_copy(
        update={"message_type": src.message_type, "encoding": src.encoding, "allow_resize": True}
    )
    assert assess(req, src).verdict == "INCOMPATIBLE"
    req, src = endpoints()
    with pytest.raises(ValueError):
        assess(req, src.model_copy(update={"width": k(-1)}))


def test_image_payload_and_output_are_bounded_and_units_not_fabricated():
    req, src = endpoints()
    adapter = SensorAdapter(req, src)
    with pytest.raises(ValueError, match="INVALID_SENSOR_IMAGE"):
        adapter.adapt(image(data=b"0" * (16 * 1024**2 + 1)))
    with pytest.raises(ValueError, match="USE_EXISTING_PX4"):
        adapter.adapt({"position": [0, 0, 0]})
    assert adapter.emitted == 0


def test_bad_calibration_frame_or_timestamp_cannot_be_applied_to_image():
    req, src = endpoints(calibration=k(True))
    req = req.model_copy(update={"calibration_required": True})
    calibration = CameraInfoFrame(
        "/info", "different_frame", 0, 2, 1, (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    )
    with pytest.raises(ValueError, match="BINDING_MISMATCH"):
        SensorAdapter(req, src).adapt(image(), calibration)


def test_declared_timestamp_source_mismatch_is_not_clock_conversion():
    req, src = endpoints(timestamp_source=k("UNSYNCHRONIZED_DEVICE_CLOCK"))
    assert assess(req, src).verdict == "INCOMPATIBLE"


def test_vector_basis_change_rebinds_explicit_target_frame_and_retains_stamp():
    req, src = endpoints(
        kind="VECTOR3",
        message_type=k("geometry_msgs/msg/Vector3Stamped"),
        coordinate_system=k("NED"),
        units=k("m/s"),
        frame_id=k("local_ned"),
    )
    req = req.model_copy(
        update={
            "kind": "VECTOR3",
            "message_type": src.message_type,
            "coordinate_system": k("ENU"),
            "units": k("m/s"),
            "frame_id": k("local_enu"),
            "allow_ned_enu": True,
        }
    )
    out = SensorAdapter(req, src).adapt(Vector3Frame("/camera", "local_ned", 123, (1.0, 2.0, -3.0)))
    assert out.frame_id == "local_enu" and out.xyz == (2.0, 1.0, 3.0) and out.stamp_ns == 123


def test_image_declared_units_or_coordinates_are_not_silently_ignored():
    req, src = endpoints()
    req = req.model_copy(update={"units": k("pixels"), "coordinate_system": k("OPTICAL")})
    assert assess(req, src).verdict == "UNKNOWN"
    src = src.model_copy(update={"units": k("meters"), "coordinate_system": k("OPTICAL")})
    assert assess(req, src).verdict == "INCOMPATIBLE"
