"""User-owned world data and review plans; never map synthesis or execution grants."""

from typing import Literal

from pydantic import Field, model_validator

from .base import SHA256, Contract, Text, content_hash
from .harness import ContainerHarnessSpecification
from .profiles import HardwareInfo
from .runtime import BaselinePlan


class GazeboWorldCapabilities(Contract):
    """Runtime declarations must come from the selected image, not map content."""

    gazebo_release: Text = "harmonic"
    sdf_versions: tuple[Text, ...] = ()
    plugin_filenames: tuple[Text, ...] = ()
    runtime_manifest_sha256: SHA256 | None = None


class WorldResource(Contract):
    path: Text
    sha256: SHA256
    size_bytes: int = Field(ge=0, strict=True)


class WorldSensor(Contract):
    name: Text
    sensor_type: Text
    gazebo_topic: Text | None = None


class SimulationTopicBinding(Contract):
    gazebo_topic: str = Field(pattern=r"^/[A-Za-z0-9_/]+$")
    ros_topic: str = Field(pattern=r"^/[A-Za-z0-9_/]+$")
    ros_type: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*/msg/[A-Za-z][A-Za-z0-9_]*$")
    direction: Literal["GAZEBO_TO_ROS"] = "GAZEBO_TO_ROS"
    type_compatibility: Literal["UNKNOWN", "DECLARED"] = "UNKNOWN"


class CameraBridgeBinding(SimulationTopicBinding):
    """Explicit sensor mapping only; neither a discovery observation nor a grant."""

    ros_type: Literal["sensor_msgs/msg/Image", "sensor_msgs/msg/CameraInfo"]
    ros_topic: str = Field(pattern=r"^/[A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*)*$")

    @model_validator(mode="after")
    def valid_sensor_topics(self):
        for topic in (self.gazebo_topic, self.ros_topic):
            if len(topic) > 1024 or topic == "/" or "//" in topic or topic.endswith("/"):
                raise ValueError("CAMERA_BRIDGE_TOPIC_INVALID")
        return self


class UserWorldInspection(Contract):
    selected_world: Text
    world_name: Text
    sdf_version: Text
    resources: tuple[WorldResource, ...] = Field(min_length=1, max_length=256)
    symlinks: dict[str, str] = Field(default_factory=dict, max_length=256)
    sensors: tuple[WorldSensor, ...] = Field(default=(), max_length=256)
    plugins: tuple[Text, ...] = Field(default=(), max_length=256)
    capabilities: GazeboWorldCapabilities
    compatibility: Literal["DECLARED_SUPPORTED", "UNKNOWN"]
    unknowns: tuple[Text, ...]
    evidence: Literal["STATIC"] = "STATIC"
    execution_authority: Literal[False] = False


class UserWorldHarnessPlan(Contract):
    world: UserWorldInspection
    world_sha256: SHA256
    specification: ContainerHarnessSpecification
    hardware: HardwareInfo
    benchmark: BaselinePlan
    topic_bindings: tuple[SimulationTopicBinding, ...] = Field(default=(), max_length=128)
    requested_limits: dict[str, object]
    limitations: tuple[Text, ...]
    status: Literal["REVIEW_REQUIRED", "BLOCKED"]
    blockers: tuple[Text, ...]
    resource_enforcement: Literal["NOT_OBSERVED"] = "NOT_OBSERVED"
    connection_state: Literal["PLANNED"] = "PLANNED"
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def consistent_status(self):
        if self.world_sha256 != content_hash(self.world.model_dump(mode="json")):
            raise ValueError("WORLD_PLAN_HASH_MISMATCH")
        if (self.status == "BLOCKED") != bool(self.blockers):
            raise ValueError("WORLD_PLAN_STATUS_MISMATCH")
        if len({b.ros_topic for b in self.topic_bindings}) != len(self.topic_bindings):
            raise ValueError("WORLD_DUPLICATE_ROS_BINDING")
        return self
