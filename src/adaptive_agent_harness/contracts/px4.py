"""Read-only PX4 SITL telemetry boundaries; no flight or execution authority."""

from collections.abc import Mapping
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, StrictInt, model_validator

from .base import SHA256, Contract, EvidenceKind, content_hash
from .integration import IntegrationApproval
from .llm import SessionAudit

MESSAGE_TYPES = {
    "vehicle_status": "VehicleStatus",
    "vehicle_local_position": "VehicleLocalPosition",
    "vehicle_attitude": "VehicleAttitude",
    "battery_status": "BatteryStatus",
}


class PX4TopicBinding(Contract):
    key: Literal["vehicle_status", "vehicle_local_position", "vehicle_attitude", "battery_status"]
    message_version: int = Field(ge=0, le=99, strict=True)
    definition_sha256: SHA256
    firmware_definition_sha256: SHA256

    @model_validator(mode="after")
    def exact_definition(self):
        if self.definition_sha256 != self.firmware_definition_sha256:
            raise ValueError("PX4_MESSAGE_TRANSLATION_REQUIRED")
        return self

    @property
    def topic(self) -> str:
        suffix = f"_v{self.message_version}" if self.message_version else ""
        return f"/fmu/out/{self.key}{suffix}"

    @property
    def ros_type(self) -> str:
        return f"px4_msgs/msg/{MESSAGE_TYPES[self.key]}"


class PX4LocalRuntimeImage(Contract):
    """Exact locally built image provenance. This is evidence, never permission."""

    image_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    manifest_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    base_image_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    upstream_base_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    base_rootfs_diff_ids: tuple[str, ...] = Field(min_length=1, max_length=64)
    bundle_manifest_sha256: SHA256
    context_sha256: SHA256
    recipe_sha256: SHA256
    runtime_policy_sha256: SHA256
    environment_sha256: SHA256
    firmware_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    messages_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    definition_sha256: dict[str, SHA256]
    type_hashes: dict[str, str]
    gazebo: Literal["harmonic"] = "harmonic"
    gazebo_sim_package_version: str = Field(pattern=r"^8\.[A-Za-z0-9.+:~_-]{1,100}$")
    ros_distro: Literal["jazzy"] = "jazzy"
    xrce_version: Literal["2.4.3"] = "2.4.3"
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def complete_provenance(self):
        import re

        if self.image_id == self.base_image_id:
            raise ValueError("PX4_RUNTIME_IMAGE_MUST_BE_DERIVED")
        if any(re.fullmatch(r"sha256:[0-9a-f]{64}", d) is None for d in self.base_rootfs_diff_ids):
            raise ValueError("PX4_BASE_LAYER_DIGEST_INVALID")
        if set(self.definition_sha256) != set(MESSAGE_TYPES) or set(self.type_hashes) != set(
            MESSAGE_TYPES.values()
        ):
            raise ValueError("PX4_LOCAL_TYPESUPPORT_INCOMPLETE")
        if any(
            re.fullmatch(r"RIHS01_[0-9a-f]{64}", h) is None or h == "RIHS01_" + "0" * 64
            for h in self.type_hashes.values()
        ):
            raise ValueError("PX4_LOCAL_TYPE_HASH_INVALID")
        return self

    @property
    def reference(self) -> str:
        return "aah-px4-runtime@" + self.manifest_digest


class PX4TelemetryProfile(Contract):
    workload_id: UUID = Field(default_factory=uuid4)
    image_reference: str = Field(
        pattern=r"^(?:docker.io/px4io/px4-sitl-gazebo-ros2|aah-px4-runtime)@sha256:[0-9a-f]{64}$"
    )
    # Omit absent qualification to preserve historical official-profile hashes.
    local_runtime: PX4LocalRuntimeImage | None = Field(default=None, exclude_if=lambda v: v is None)
    firmware_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    messages_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    messages_origin: Literal["PX4_MSGS_GIT", "GENERATED_FROM_FIRMWARE"] = "PX4_MSGS_GIT"
    message_evidence: Literal["EXPECTED_FROM_FIRMWARE", "IMAGE_DEFINITIONS_VERIFIED"]
    ros_distro: Literal["jazzy"] = "jazzy"
    gazebo: Literal["harmonic"] = "harmonic"
    xrce_version: Literal["2.4.3"] = "2.4.3"
    network: Literal["SINGLE_CONTAINER_LOOPBACK"] = "SINGLE_CONTAINER_LOOPBACK"
    xrce_udp_port: Literal[8888] = 8888
    domain_id: Literal[42] = 42
    topics: tuple[PX4TopicBinding, ...] = Field(min_length=1, max_length=4)
    cpu_affinity: tuple[StrictInt, StrictInt] = (0, 1)
    ram_bytes: Literal[3221225472] = 3 * 1024**3
    pids: Literal[128] = 128
    scratch_bytes: Literal[67108864] = 64 * 1024**2
    startup_seconds: Literal[90] = 90
    observation_seconds: Literal[5] = 5
    timeout_seconds: Literal[150] = 150
    cleanup_seconds: Literal[5] = 5
    max_events: int = Field(default=2048, ge=16, le=2048, strict=True)
    flight_control: Literal[False] = False
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def unique_topics_and_cpus(self):
        if len({t.key for t in self.topics}) != len(self.topics):
            raise ValueError("PX4_DUPLICATE_TOPIC")
        if tuple(sorted(set(self.cpu_affinity))) != self.cpu_affinity or min(self.cpu_affinity) < 0:
            raise ValueError("PX4_CPU_AFFINITY_INVALID")
        q = self.local_runtime
        if self.image_reference.startswith("aah-px4-runtime@"):
            if q is None:
                raise ValueError("PX4_LOCAL_RUNTIME_QUALIFICATION_REQUIRED")
            if (
                q.reference != self.image_reference
                or q.firmware_revision != self.firmware_revision
                or q.messages_revision != self.messages_revision
                or self.message_evidence != "IMAGE_DEFINITIONS_VERIFIED"
                or q.runtime_policy_sha256 != px4_runtime_policy_hash(self)
                or any(q.definition_sha256[t.key] != t.definition_sha256 for t in self.topics)
            ):
                raise ValueError("PX4_LOCAL_RUNTIME_BINDING_CHANGED")
        elif q is not None:
            raise ValueError("PX4_LOCAL_QUALIFICATION_CANNOT_ATTEST_OFFICIAL_IMAGE")
        return self


def px4_runtime_policy_hash(profile: PX4TelemetryProfile | Mapping[str, object]) -> str:
    keys = (
        "network",
        "xrce_udp_port",
        "domain_id",
        "cpu_affinity",
        "ram_bytes",
        "pids",
        "scratch_bytes",
        "startup_seconds",
        "observation_seconds",
        "timeout_seconds",
        "cleanup_seconds",
        "flight_control",
        "max_events",
    )
    return content_hash(
        {
            **{
                k: profile[k] if isinstance(profile, Mapping) else getattr(profile, k) for k in keys
            },
            "cpu_cores": 2,
            "read_only_rootfs": True,
            "user": "65532:65532",
            "cap_drop": "ALL",
            "no_new_privileges": True,
            "swap_bytes": 0,
        }
    )


class TelemetryEvent(Contract):
    topic: str = Field(
        pattern=r"^/fmu/out/(?:vehicle_status|vehicle_local_position|vehicle_attitude|battery_status)(?:_v[1-9][0-9]?)?$"
    )
    ros_type: str = Field(
        pattern=r"^px4_msgs/msg/(?:VehicleStatus|VehicleLocalPosition|VehicleAttitude|BatteryStatus)$"
    )
    receive_id: int = Field(gt=0, strict=True)
    timestamp_us: int = Field(ge=0, strict=True)
    received_monotonic_ns: int = Field(ge=0, strict=True)
    payload_sha256: SHA256
    valid: StrictBool
    state_sha256: SHA256
    publisher_sequence: int | None = Field(default=None, ge=0, strict=True)


class TelemetryReport(Contract):
    workload_id: UUID
    profile_sha256: SHA256
    evidence: EvidenceKind = EvidenceKind.UNVERIFIED
    start_ns: int = Field(ge=0, strict=True)
    finish_ns: int = Field(gt=0, strict=True)
    events: tuple[TelemetryEvent, ...] = Field(max_length=2048)
    dropped_after_capture_limit: int = Field(default=0, ge=0, strict=True)
    discovery_seconds: float | None = Field(default=None, ge=0)
    resource_probes: dict[str, StrictBool] = Field(default_factory=dict, max_length=15)
    kernel_memory_peak_charged_bytes: int | None = Field(default=None, ge=0, strict=True)
    failure: (
        Literal[
            "PX4_EXITED",
            "DDS_AGENT_EXITED",
            "ROS_NODE_CRASH",
            "TOPIC_TIMEOUT",
            "TYPE_MISMATCH",
            "CONTAINER_TIMEOUT",
            "RESOURCE_VIOLATION",
            "CLEANUP_FAILED",
        ]
        | None
    ) = None
    # These must come from an approved runtime observer, not message data.
    # Live attestation is supplied separately to the validator.


class TelemetryTopicMetrics(Contract):
    topic: str
    received: int = Field(ge=0)
    valid: int = Field(ge=0)
    invalid: int = Field(ge=0)
    duplicates: int = Field(ge=0)
    timestamp_regressions: int = Field(ge=0)
    source_sequence_missing: int | None = Field(default=None, ge=0)
    state_changes: int = Field(ge=0)
    throughput_hz: float = Field(ge=0)
    interarrival_p50_ms: float | None = Field(default=None, ge=0)
    interarrival_p95_ms: float | None = Field(default=None, ge=0)
    absolute_latency_ms: None = None
    clock_status: Literal["UNKNOWN_UNSYNCHRONIZED"] = "UNKNOWN_UNSYNCHRONIZED"


class TelemetryResult(Contract):
    evidence: EvidenceKind
    report_sha256: SHA256
    profile_sha256: SHA256
    topics: tuple[TelemetryTopicMetrics, ...]
    discovery_seconds: float | None = Field(default=None, ge=0)
    kernel_memory_peak_charged_bytes: int | None = Field(default=None, ge=0, strict=True)
    status: Literal["MOCK_VALIDATED", "LIVE_VALIDATED", "BLOCKED"]
    error_code: str | None = None
    execution_authority: Literal[False] = False


class TelemetryRuntimeEvidence(Contract):
    """Trusted adapter observations, supplied outside the guest report."""

    approval: IntegrationApproval
    cleanup_approval: IntegrationApproval
    request: dict
    cleanup_request: dict
    exit_code: StrictInt
    timeout: StrictBool
    oom: StrictBool
    policy_verified: StrictBool
    children_reaped: StrictBool
    container_removed: StrictBool
    image_definitions_verified: StrictBool


class PX4TelemetryState(Contract):
    payload_kind: Literal["PX4_TELEMETRY_V1"] = "PX4_TELEMETRY_V1"
    session_id: UUID = Field(default_factory=uuid4)
    profile: PX4TelemetryProfile
    source_sha256: SHA256
    stage: Literal["PREPARED", "RUNNING", "COMPLETED", "BLOCKED"] = "PREPARED"
    result: TelemetryResult | None = None
    reports: SessionAudit = Field(default_factory=SessionAudit)
    execution_authority: Literal[False] = False
