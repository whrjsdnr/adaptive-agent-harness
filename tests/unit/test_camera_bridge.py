"""Camera review plans do not establish publication, DATA_FIT or Live authority."""

import hashlib
import json

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts.user_world import CameraBridgeBinding, SimulationTopicBinding
from adaptive_agent_harness.porting.user_world import inspect_sensor_definitions, plan_camera_bridge


def model(root, name, body):
    path = root / "models" / name / "model.sdf"
    path.parent.mkdir(parents=True)
    path.write_text(f'<sdf version="1.9"><model name="{name}">{body}</model></sdf>')
    return path.relative_to(root).as_posix()


def test_bare_model_include_joins_declared_camera_without_publication(tmp_path):
    paths = (
        model(tmp_path, "x500", "<include><uri>model://base</uri></include>"),
        model(tmp_path, "base", ""),
        model(
            tmp_path,
            "candidate",
            "<include><uri>x500</uri></include><include><uri>model://cam</uri></include>",
        ),
        model(
            tmp_path,
            "cam",
            '<link><sensor name="rgb" type="camera"><gz_frame_id>camera_link</gz_frame_id><camera><image><width>1280</width><height>960</height></image></camera><update_rate>30</update_rate></sensor></link>',
        ),
    )
    default = inspect_sensor_definitions(tmp_path, paths)
    candidate = inspect_sensor_definitions(tmp_path, paths, active_models=("candidate",))
    assert not default["sensors"][0]["in_selected_model_closure"]
    assert candidate["active_include_closure"] == [
        "base",
        "cam",
        "candidate",
        "world:default",
        "x500",
    ]
    assert not candidate["unresolved_selected_includes"]
    sensor = candidate["sensors"][0]
    assert sensor["declared_frame_id"] == "camera_link"
    assert sensor["topic"] is None and sensor["encoding"] is None
    assert sensor["published"] is None and sensor["ros2_topic"] is None


@pytest.mark.parametrize(
    "uri", ["../cam", "file:///tmp/cam", "https://fuel/cam", "model://../cam", "/cam"]
)
def test_bare_include_never_resolves_paths_or_downloads(tmp_path, uri):
    path = model(tmp_path, "x500", f"<include><uri>{uri}</uri></include>")
    result = inspect_sensor_definitions(tmp_path, (path,))
    assert result["unresolved_selected_includes"][0]["model"] is None


def test_bare_include_cycle_is_rejected(tmp_path):
    path = model(tmp_path, "x500", "<include><uri>x500</uri></include>")
    with pytest.raises(ValueError, match="INCLUDE_CYCLE"):
        inspect_sensor_definitions(tmp_path, (path,))


def test_depth_and_duplicate_format_declarations_remain_explicit(tmp_path):
    path = model(
        tmp_path,
        "x500",
        '<link><sensor name="depth" type="depth_camera"><camera><image><format>R_FLOAT32</format><format>R8G8B8</format></image></camera></sensor></link>',
    )
    sensor = inspect_sensor_definitions(tmp_path, (path,))["sensors"][0]
    assert sensor["declared_formats"] == ["R_FLOAT32", "R8G8B8"]
    assert sensor["encoding"] is None
    assert sensor["published"] is None  # Inspection does not validate ambiguous SDF.


def test_bridge_remaps_read_only_preserving_time_and_frame(tmp_path):
    plan = plan_camera_bridge(
        (
            CameraBridgeBinding(
                gazebo_topic="/camera/image",
                ros_topic="/aah/image",
                ros_type="sensor_msgs/msg/Image",
            ),
            CameraBridgeBinding(
                gazebo_topic="/camera/info",
                ros_topic="/aah/info",
                ros_type="sensor_msgs/msg/CameraInfo",
            ),
        )
    )
    assert {row["direction"] for row in plan["configuration"]} == {"GZ_TO_ROS"}
    assert {row["gz_type_name"] for row in plan["configuration"]} == {
        "gz.msgs.Image",
        "gz.msgs.CameraInfo",
    }
    assert all(
        row["qos_profile"] == "SENSOR_DATA" and row["publisher_queue"] == 1
        for row in plan["configuration"]
    )
    assert "override_frame_id" not in str(plan["proposed_argv"])
    assert "override_timestamps_with_wall_time:=false" in plan["proposed_argv"]
    assert (
        plan["configuration_sha256"]
        == hashlib.sha256(plan["configuration_yaml"].encode()).hexdigest()
    )
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    restored = json.loads(path.read_text())
    assert restored["data_fit"] == "NOT_EVALUATED"
    assert not restored["execution_authority"]
    assert restored["status"] == "PLANNED_NOT_EXECUTABLE"


@pytest.mark.parametrize(
    "topic",
    ["/", "//image", "/image/", "/image\n- direction: ROS_TO_GZ", "/image@other", "/image;echo"],
)
def test_bridge_rejects_unsafe_or_ambiguous_topic(topic):
    with pytest.raises(ValidationError):
        CameraBridgeBinding(
            gazebo_topic=topic, ros_topic="/image", ros_type="sensor_msgs/msg/Image"
        )


def test_bridge_cannot_route_control_or_services():
    binding = SimulationTopicBinding(
        gazebo_topic="/cmd", ros_topic="/cmd", ros_type="geometry_msgs/msg/Twist"
    )
    with pytest.raises(ValidationError):
        plan_camera_bridge((binding,))
    with pytest.raises(ValidationError):
        CameraBridgeBinding(
            gazebo_topic="/image",
            ros_topic="/image",
            ros_type="sensor_msgs/msg/Image",
            direction="ROS_TO_GZ",
        )


def test_bridge_requires_unique_explicit_topics():
    binding = CameraBridgeBinding(
        gazebo_topic="/image", ros_topic="/image", ros_type="sensor_msgs/msg/Image"
    )
    for bindings in ((), (binding,) * 9):
        with pytest.raises(ValueError, match="BINDING_LIMIT"):
            plan_camera_bridge(bindings)
    with pytest.raises(ValueError, match="DUPLICATE_TOPIC"):
        plan_camera_bridge((binding, binding))


@pytest.mark.parametrize("topic", ["/1image", "/camera/1image", "/" + "a" * 1024])
def test_ros_topic_contract_rejects_invalid_tokens_and_unbounded_names(topic):
    with pytest.raises(ValidationError):
        CameraBridgeBinding(
            gazebo_topic="/image", ros_topic=topic, ros_type="sensor_msgs/msg/Image"
        )
