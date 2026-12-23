"""Discovery fixtures never claim Gazebo, ROS2 or user-Agent execution."""

import sys
from pathlib import Path
from types import SimpleNamespace as N

import pytest

from adaptive_agent_harness.porting.sensor_discovery import discovery_reader_overlay
from adaptive_agent_harness.porting.user_world import inspect_sensor_definitions
from adaptive_agent_harness.runtime.sensor_discovery import SensorDiscovery, gazebo_snapshot


class Node:
    def __init__(self, topics=None, publishers=True):
        self.topics = topics or [("/image", ["sensor_msgs/msg/Image"])]
        self.publishers = publishers
        self.callbacks = {}

    def get_topic_names_and_types(self):
        return self.topics

    def get_publishers_info_by_topic(self, topic):
        return (
            [
                N(
                    node_name="camera",
                    node_namespace="/",
                    qos_profile=N(reliability=1, durability=2, history=1, depth=5),
                )
            ]
            if self.publishers
            else []
        )

    def create_subscription(self, cls, topic, callback, qos):
        self.callbacks[topic] = callback
        return topic

    def destroy_subscription(self, handle):
        return True


@pytest.fixture
def type_support(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "sensor_msgs.msg", N(Image=object, CompressedImage=object, CameraInfo=object)
    )
    monkeypatch.setitem(sys.modules, "rclpy.qos", N(qos_profile_sensor_data=N(depth=5)))


def message():
    return N(
        header=N(frame_id="camera", stamp=N(sec=1, nanosec=5)),
        width=2,
        height=1,
        step=6,
        encoding="bgr8",
        data=b"abcdef",
    )


def test_real_publishers_required_before_sensor_subscription(type_support):
    node = Node(publishers=False)
    probe = SensorDiscovery(node)
    probe.discover()
    assert not node.callbacks
    assert probe.topics["/image"]["received"] == 0
    assert probe.topics["/image"]["publishers"] == []


def test_message_measurements_preserve_time_and_do_not_invent_latency(type_support, monkeypatch):
    node = Node()
    ticks = iter([0, 1_000_000_000, 1_500_000_000])
    probe = SensorDiscovery(node, clock=lambda: next(ticks))
    probe.discover()
    node.callbacks["/image"](message())
    node.callbacks["/image"](message())
    probe.close()
    monkeypatch.setattr(
        "adaptive_agent_harness.runtime.sensor_discovery.gazebo_snapshot",
        lambda: {"topics": ["/imu"], "types": None},
    )
    row = probe.snapshot()["ros_topics"]["/image"]
    assert row["received"] == 2 and row["receive_rate_hz"] == 2.0
    assert row["stamps_ns"] == [1_000_000_005] * 2
    assert row["absolute_latency"] is None and row["packet_loss"] is None
    assert row["adapter_execution"] == "NOT_RUN"
    assert probe.closed


@pytest.mark.parametrize(
    "field,value", [("step", 5), ("width", 0), ("data", b""), ("height", 9000)]
)
def test_invalid_image_never_becomes_received(type_support, field, value):
    probe = SensorDiscovery(Node())
    probe.discover()
    m = message()
    setattr(m, field, value)
    with pytest.raises(ValueError):
        probe.receive("/image", m)
    assert probe.topics["/image"]["received"] == 0


def test_capture_is_bounded_and_skips_are_not_packet_loss(type_support):
    probe = SensorDiscovery(Node())
    probe.discover()
    for _ in range(130):
        probe.receive("/image", message())
    assert probe.topics["/image"]["received"] == 128 and probe.skipped == 2
    assert len(probe.topics["/image"]["stamps_ns"]) == 8


def test_unknown_type_support_and_missing_camera_not_fake_data(monkeypatch):
    monkeypatch.setitem(sys.modules, "sensor_msgs.msg", None)
    probe = SensorDiscovery(Node())
    probe.discover()
    assert probe.topics["/image"]["subscription"].startswith("TYPE_SUPPORT_UNAVAILABLE")
    assert probe.topics["/image"]["received"] == 0
    empty = SensorDiscovery(
        Node(topics=[("/fmu/out/vehicle_status_v1", ["px4_msgs/msg/VehicleStatus"])])
    )
    empty.discover()
    assert not empty.subscriptions


def test_graph_limits_type_change_and_cleanup_failure(type_support):
    node = Node()
    probe = SensorDiscovery(node, clock=lambda: 0)
    probe.discover()
    probe.last_scan = None
    node.topics = [("/image", ["std_msgs/msg/String"])]
    with pytest.raises(ValueError, match="TYPE_CHANGED"):
        probe.discover()
    node.destroy_subscription = lambda _: False
    with pytest.raises(ValueError, match="CLEANUP_FAILED"):
        probe.close()
    probe = SensorDiscovery(Node(topics=[(str(i), []) for i in range(129)]))
    with pytest.raises(ValueError, match="TOPIC_LIMIT"):
        probe.discover()


def test_gazebo_query_does_not_guess_unsupported_cli_flags_or_retry(monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return N(returncode=255, stdout=b"help", stderr=b"")

    monkeypatch.setattr("adaptive_agent_harness.runtime.sensor_discovery.subprocess.run", run)
    with pytest.raises(ValueError, match="QUERY_FAILED:255"):
        gazebo_snapshot()
    assert calls == [["/opt/harness/gz", "topic", "-l"]]


def test_reader_overlay_seals_exact_hooks_without_import_execution():
    reader = Path("tests/fixtures/px4_telemetry_agent/app.py").read_bytes()
    hook = Path("src/adaptive_agent_harness/runtime/sensor_discovery.py").read_bytes()
    result = discovery_reader_overlay(reader, hook)
    assert b"sensor_discovery" in result and b"sensor_probe.close()" in result
    assert Path("tests/fixtures/px4_telemetry_agent/app.py").read_bytes() == reader
    with pytest.raises(ValueError, match="HOOK_CONTRACT_CHANGED"):
        discovery_reader_overlay(reader.replace(b"    start = time.monotonic_ns()\n", b""), hook)


def sdf(root, path, text):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return path


def test_static_selected_closure_excludes_other_models_and_worlds(tmp_path):
    paths = (
        sdf(tmp_path, "worlds/default.sdf", '<sdf><world name="default"/></sdf>'),
        sdf(
            tmp_path,
            "worlds/other.sdf",
            '<sdf><world name="other"><include><uri>model://camera</uri></include></world></sdf>',
        ),
        sdf(
            tmp_path,
            "models/x500/model.sdf",
            '<sdf><model name="x500"><include><uri>model://base</uri></include></model></sdf>',
        ),
        sdf(
            tmp_path,
            "models/base/model.sdf",
            '<sdf><model name="base"><link><sensor name="imu" type="imu"/></link></model></sdf>',
        ),
        sdf(
            tmp_path,
            "models/camera/model.sdf",
            '<sdf><model name="camera"><link><sensor name="rgb" type="camera"><camera><image><width>640</width></image></camera></sensor></link></model></sdf>',
        ),
    )
    result = inspect_sensor_definitions(tmp_path, paths)
    assert [s["name"] for s in result["sensors"] if s["in_selected_model_closure"]] == ["imu"]
    assert all(s["published"] is None for s in result["sensors"])


@pytest.mark.parametrize("fault", ["symlink", "hardlink", "escape", "entity"])
def test_sdf_inspection_preserves_path_and_xml_guards(tmp_path, fault):
    import os

    p = tmp_path / "a.sdf"
    text = '<sdf><world name="default"/></sdf>'
    if fault == "entity":
        p.write_text("<!DOCTYPE sdf>" + text)
    elif fault == "escape":
        p.write_text(text)
    else:
        origin = tmp_path / "origin.sdf"
        origin.write_text(text)
        if fault == "symlink":
            p.symlink_to(origin)
        else:
            os.link(origin, p)
    with pytest.raises(ValueError):
        inspect_sensor_definitions(tmp_path, ("../a.sdf" if fault == "escape" else "a.sdf",))


def test_sensor_declaration_include_cycle_is_not_accepted(tmp_path):
    p = sdf(
        tmp_path,
        "models/x500/model.sdf",
        '<sdf><model name="x500"><include><uri>model://x500</uri></include></model></sdf>',
    )
    with pytest.raises(ValueError, match="INCLUDE_CYCLE"):
        inspect_sensor_definitions(tmp_path, (p,))


def test_measured_data_profile_requires_reception_and_preserves_unknowns(type_support, monkeypatch):
    from adaptive_agent_harness.porting.sensor_discovery import observed_data_profile

    probe = SensorDiscovery(Node())
    probe.discover()
    monkeypatch.setattr(
        "adaptive_agent_harness.runtime.sensor_discovery.gazebo_snapshot", lambda: {}
    )
    assert not observed_data_profile(
        probe.snapshot(), run_id="fixture", receipt_sha256="a" * 64
    ).sources
    probe.receive("/image", message())
    probe.close()
    source = observed_data_profile(
        probe.snapshot(), run_id="fixture", receipt_sha256="a" * 64
    ).sources[0]
    assert source.available.evidence.value == "MEASURED" and source.synchronized.value is None
    assert source.rate_hz.value is None  # One sample cannot establish a rate.
    assert source.observation_run_id == "fixture"


def test_supervisor_keeps_sensor_metadata_outside_strict_telemetry_schema():
    from adaptive_agent_harness.porting.sensor_discovery import discovery_supervisor_overlay

    raw = Path("tests/fixtures/px4_simulation/supervisor.py").read_bytes()
    overlay = discovery_supervisor_overlay(raw)
    assert b'sensor_report = report.pop("sensor_discovery", None)' in overlay
    assert b"sensor_discovery=sensor_report" in overlay
    assert Path("tests/fixtures/px4_simulation/supervisor.py").read_bytes() == raw
    with pytest.raises(ValueError, match="SUPERVISOR_HOOK_CONTRACT_CHANGED"):
        discovery_supervisor_overlay(raw.replace(b"        telemetry=report,\n", b""))
