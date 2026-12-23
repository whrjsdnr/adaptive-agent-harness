"""ROS 2 synthetic topic contracts; no network or execution authority."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, StrictInt, model_validator

from .base import SHA256, Contract, EvidenceKind
from .harness import ContainerPlatform, ImageReference
from .llm import SessionAudit


class ROS2RuntimeProfile(Contract):
    distro: Literal["jazzy"] = "jazzy"
    platform: ContainerPlatform = ContainerPlatform.LINUX_AMD64
    image_reference: ImageReference
    workload_id: UUID = Field(default_factory=uuid4)
    domain_id: Literal[42] = 42
    rmw: Literal["rmw_fastrtps_cpp"] = "rmw_fastrtps_cpp"
    discovery: Literal["LOCALHOST"] = "LOCALHOST"
    network_mode: Literal["none"] = "none"
    messages: int = Field(default=100, ge=10, le=256, strict=True)
    rate_hz: int = Field(default=100, ge=10, le=100, strict=True)
    discovery_seconds: Literal[5] = 5
    drain_seconds: Literal[2] = 2
    timeout_seconds: Literal[30] = 30
    cleanup_seconds: Literal[5] = 5
    cpu_affinity: tuple[StrictInt, StrictInt] = (0, 1)
    ram_bytes: Literal[536870912] = 536870912
    pids: Literal[64] = 64
    scratch_bytes: Literal[16777216] = 16777216

    @model_validator(mode="after")
    def exact_policy(self):
        import re

        if not re.fullmatch(
            r"(?:docker.io/library/)?ros@sha256:[0-9a-f]{64}", self.image_reference
        ):
            raise ValueError("ROS2_OFFICIAL_IMMUTABLE_IMAGE_REQUIRED")
        if tuple(sorted(set(self.cpu_affinity))) != self.cpu_affinity or min(self.cpu_affinity) < 0:
            raise ValueError("ROS2_AFFINITY_INVALID")
        if self.messages / self.rate_hz + self.discovery_seconds + self.drain_seconds > 20:
            raise ValueError("ROS2_WORKLOAD_EXCEEDS_RUN_BUDGET")
        return self


class ROS2Received(Contract):
    message_id: str = Field(pattern=r"^[0-9a-f]{32}:[0-9]{1,4}$")
    sequence: int = Field(ge=0, le=999, strict=True)
    sent_ns: int = Field(ge=0, strict=True)
    received_ns: int = Field(ge=0, strict=True)


class ROS2GuestReport(Contract):
    protocol: Literal["AAH_ROS2_TOPIC_V1"]
    workload_id: UUID
    profile_sha256: SHA256
    published: int = Field(ge=0, le=1000, strict=True)
    events: tuple[ROS2Received, ...] = Field(max_length=2000)
    invalid_messages: int = Field(ge=0, strict=True)
    health_received: StrictBool
    discovery_seconds: float = Field(ge=0, le=5)
    publisher_startup_seconds: float = Field(ge=0, le=20)
    subscriber_startup_seconds: float = Field(ge=0, le=20)
    started_ns: int = Field(ge=0, strict=True)
    finished_ns: int = Field(ge=0, strict=True)
    elapsed_seconds: float = Field(gt=0, le=30)
    cpu_seconds: float = Field(ge=0)
    sampled_tree_rss_swap_bytes: int = Field(ge=0, strict=True)
    cgroup_memory_peak_charged_bytes: int = Field(ge=0, strict=True)
    graceful_shutdown: StrictBool
    children_reaped: StrictBool
    publisher_pid: int = Field(gt=0, strict=True)
    subscriber_pid: int = Field(gt=0, strict=True)
    observed_udp_local_ports: tuple[StrictInt, ...] = Field(max_length=32)
    probe: dict[str, StrictBool]


class ROS2TopicMetrics(Contract):
    evidence: EvidenceKind = EvidenceKind.UNVERIFIED
    published: int = Field(ge=0)
    unique_received: int = Field(ge=0)
    lost: int = Field(ge=0)
    duplicates: int = Field(ge=0)
    reordered: int = Field(ge=0)
    loss_ratio: float = Field(ge=0, le=1)
    throughput_messages_per_second: float | None = Field(default=None, ge=0)
    latency_mean_ms: float | None = Field(default=None, ge=0)
    latency_p50_ms: float | None = Field(default=None, ge=0)
    latency_p95_ms: float | None = Field(default=None, ge=0)
    discovery_seconds: float = Field(ge=0)
    startup_seconds: float = Field(ge=0)
    cpu_seconds: float = Field(ge=0)
    sampled_tree_rss_swap_bytes: int = Field(ge=0)
    kernel_memory_peak_charged_bytes: int = Field(ge=0)
    topic_pass: StrictBool
    report_sha256: SHA256
    profile_sha256: SHA256


class ROS2SessionState(Contract):
    payload_kind: Literal["ROS2_TOPIC_SESSION_V1"] = "ROS2_TOPIC_SESSION_V1"
    session_id: UUID = Field(default_factory=uuid4)
    profile: ROS2RuntimeProfile
    source_sha256: SHA256
    specification_sha256: SHA256
    stage: Literal["PREPARED", "BUILDING", "RUNNING", "COMPLETED", "BLOCKED", "FAILED"] = "PREPARED"
    metrics: ROS2TopicMetrics | None = None
    receipt_sha256: SHA256 | None = None
    image_build_receipt_sha256: SHA256 | None = None
    reports: SessionAudit = Field(default_factory=SessionAudit)
    execution_authority: Literal[False] = False


class ROS2BridgePlan(Contract):
    """Telemetry-only future simulator binding, never an executable adapter grant."""

    ros_distro: Literal["jazzy"] = "jazzy"
    gazebo: Literal["harmonic"] = "harmonic"
    px4_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    px4_msgs_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    firmware_message_sha256: SHA256 | None = None
    ros_message_sha256: SHA256 | None = None
    micro_xrce_agent_version: str | None = Field(default=None, pattern=r"^\d+\.\d+\.\d+$")
    topic_mapping: Literal["VEHICLE_STATUS_SENSOR_COMBINED_CLOCK_READ_ONLY"] = (
        "VEHICLE_STATUS_SENSOR_COMBINED_CLOCK_READ_ONLY"
    )
    flight_control: Literal[False] = False
    execution_authority: Literal[False] = False
