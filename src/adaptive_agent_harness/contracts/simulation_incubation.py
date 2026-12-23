"""User-input-bound simulation incubation; preparation never authorizes execution."""

from pathlib import PurePosixPath
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, JsonValue, StrictBool, model_validator

from .base import SHA256, Contract, Text, content_hash
from .data import DataSchema
from .hardware_planning import HardwareHarnessPlan, PortingConnectionPlan
from .harness import ContainerHarnessRequest, ContainerHarnessSpecification
from .incubation import BenchmarkResult, Metric
from .llm import SessionAudit
from .optimization import ComparisonPolicy, ExperimentComparison
from .profiles import AgentProfile, HostProfile, OperationalRequirements, TargetProfile
from .px4 import PX4TelemetryProfile
from .runtime import BaselinePlan
from .simulation_benchmark import SimulationBenchmarkTrial
from .user_world import GazeboWorldCapabilities, UserWorldInspection


class SimulationAgentContract(Contract):
    """An explicit caller declaration, separate from static or actual compatibility."""

    origin: Literal["USER", "FIXTURE"]
    agent_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    source_root: Text
    entrypoint: Text
    execution_kind: Literal["PYTHON", "ROS2", "NATIVE"]
    argv: tuple[Text, ...] = Field(min_length=1, max_length=32)
    input_topics: dict[Text, Text] = Field(min_length=1, max_length=4)
    input_transport: Literal["ROS2_READ_ONLY", "JSONL_STDIN"]
    output_schema: DataSchema
    requirements: OperationalRequirements
    dependencies: tuple[Text, ...] = Field(default=(), max_length=128)
    health_contract: Text
    shutdown_contract: Text
    external_network: Literal[False] = False
    flight_control: Literal[False] = False

    @model_validator(mode="after")
    def readonly(self):
        entry = PurePosixPath(self.entrypoint)
        if entry.is_absolute() or ".." in entry.parts or "\\" in self.entrypoint:
            raise ValueError("SIMULATION_AGENT_ENTRYPOINT_ESCAPE")
        from .px4 import MESSAGE_TYPES

        allowed = {"px4_msgs/msg/" + name for name in MESSAGE_TYPES.values()}
        for topic, ros_type in self.input_topics.items():
            if not topic.startswith("/fmu/out/") or ros_type not in allowed:
                raise ValueError("SIMULATION_AGENT_READONLY_TOPIC_REQUIRED")
            stem = topic.removeprefix("/fmu/out/").split("_v", 1)[0]
            if stem not in MESSAGE_TYPES or "px4_msgs/msg/" + MESSAGE_TYPES[stem] != ros_type:
                raise ValueError("SIMULATION_AGENT_TOPIC_TYPE_MISMATCH")
        return self


class SimulationIncubationRequest(Contract):
    standalone_harness: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    benchmark_requested: StrictBool = Field(default=True, exclude_if=lambda value: value is True)
    project_root: Text
    objective: Text
    agent: SimulationAgentContract
    host: HostProfile
    target: TargetProfile
    harness_request: ContainerHarnessRequest
    runtime: PX4TelemetryProfile
    phase13_report_path: Text
    phase13_report_sha256: SHA256
    acceptance_receipt_path: Text
    acceptance_receipt_sha256: SHA256
    world_kind: Literal["USER", "VERIFIED_DEFAULT"]
    world_resource_root: Text
    selected_world: Text
    runtime_inventory_path: Text | None = None
    runtime_inventory_sha256: SHA256 | None = None
    capabilities: GazeboWorldCapabilities
    baseline: BaselinePlan
    comparison_policy: ComparisonPolicy = Field(default_factory=ComparisonPolicy)

    @model_validator(mode="after")
    def fixed_scope(self):
        if self.standalone_harness and (
            self.agent.origin != "FIXTURE"
            or self.agent.execution_kind != "ROS2"
            or self.world_kind != "VERIFIED_DEFAULT"
            or self.agent.agent_id is None
            or self.harness_request.argv
            != (
                "/usr/bin/python3",
                "-B",
                "-u",
                "/opt/harness/simulation_supervisor.py",
                "--profile",
                "/opt/harness/px4-profile.json",
                "--profile-sha256",
                content_hash(self.runtime.model_dump(mode="json")),
                "--resource-policy",
                "/opt/harness/simulation-resource-policy.json",
            )
        ):
            raise ValueError("STANDALONE_FIXED_HARNESS_BINDING_REQUIRED")
        if self.runtime.local_runtime is None:
            raise ValueError("QUALIFIED_SIMULATION_RUNTIME_REQUIRED")
        if (
            self.runtime.local_runtime.image_id
            != "sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b"
        ):
            raise ValueError("PHASE14_PINNED_RUNTIME_REQUIRED")
        if (
            self.capabilities.runtime_manifest_sha256
            != self.runtime.local_runtime.bundle_manifest_sha256
        ):
            raise ValueError("SIMULATION_CAPABILITIES_NOT_BOUND")
        if self.harness_request.image.reference != self.runtime.image_reference:
            raise ValueError("SIMULATION_AGENT_IMAGE_NOT_BOUND")
        if self.world_kind == "VERIFIED_DEFAULT" and (
            self.selected_world != "worlds/default.sdf"
            or self.runtime_inventory_path is None
            or self.runtime_inventory_sha256 is None
        ):
            raise ValueError("DEFAULT_WORLD_ACCEPTANCE_BINDING_REQUIRED")
        if (
            self.benchmark_requested
            and self.baseline.repetitions < self.comparison_policy.min_repetitions
        ):
            raise ValueError("SIMULATION_BASELINE_REPETITIONS_INSUFFICIENT")
        if self.baseline.repetitions + self.baseline.warmups > 4:
            raise ValueError("SIMULATION_BASELINE_BUDGET_EXCEEDED")
        if self.harness_request.network.effective_network_mode != "none":
            raise ValueError("SIMULATION_NETWORK_NONE_REQUIRED")
        security = self.harness_request.security
        limits = self.harness_request.resource_limits
        if (
            security.privileged
            or security.user_id != 65532
            or security.group_id != 65532
            or security.pids_limit > 128
            or not security.no_new_privileges
            or security.cap_drop != ("ALL",)
            or security.read_only_rootfs_compatible.value is not True
            or limits is None
            or limits.cpu_cores is None
            or limits.cpu_cores > 2
            or limits.ram_bytes is None
            or limits.ram_bytes > 3 * 1024**3
        ):
            raise ValueError("SIMULATION_DEV_TEST_SECURITY_OR_RESOURCE_BOUNDARY")
        return self


class AgentProcessingEvent(Contract):
    receive_id: int = Field(gt=0, strict=True)
    topic: Text
    started_monotonic_ns: int = Field(ge=0, strict=True)
    finished_monotonic_ns: int = Field(ge=0, strict=True)
    output: dict[str, JsonValue]

    @model_validator(mode="after")
    def ordered(self):
        if self.finished_monotonic_ns < self.started_monotonic_ns:
            raise ValueError("AGENT_PROCESSING_CLOCK_REGRESSED")
        return self


class AgentCollection(Contract):
    run_id: UUID
    input_ids: tuple[int, ...]
    processed_ids: tuple[int, ...]
    output_sha256: SHA256
    metrics: tuple[Metric, ...]
    evidence: Literal["SIMULATED", "MEASURED"]
    absolute_latency_ms: Literal[None] = None
    publisher_loss_rate: Literal[None] = None
    clock_sync: Literal["UNKNOWN"] = "UNKNOWN"
    runtime_outcome: Literal[
        "NOT_EXECUTED", "SUCCEEDED", "FAILED", "TIMED_OUT", "QUALITY_UNKNOWN"
    ] = "NOT_EXECUTED"


class SimulationIncubationPlan(Contract):
    request: SimulationIncubationRequest
    request_sha256: SHA256
    agent: AgentProfile
    world: UserWorldInspection
    world_sha256: SHA256
    specification: ContainerHarnessSpecification
    hardware_plan: HardwareHarnessPlan
    porting_plan: PortingConnectionPlan
    runtime_image_verified_by_prior_receipt: Literal[True] = True
    current_resource_enforcement: Literal["NOT_OBSERVED"] = "NOT_OBSERVED"
    execution_readiness: Literal["REVIEW_REQUIRED", "BLOCKED"]
    blockers: tuple[Text, ...]
    limitations: tuple[Text, ...]
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def bound(self):
        if self.request_sha256 != content_hash(
            self.request.model_dump(mode="json")
        ) or self.world_sha256 != content_hash(self.world.model_dump(mode="json")):
            raise ValueError("SIMULATION_INCUBATION_BINDING_CHANGED")
        if self.specification.agent_source_sha256 != self.agent.source.content_sha256:
            raise ValueError("SIMULATION_AGENT_SOURCE_NOT_BOUND")
        if (self.execution_readiness == "BLOCKED") != bool(self.blockers):
            raise ValueError("SIMULATION_PLAN_STATUS_MISMATCH")
        return self


class SimulationLiveReference(Contract):
    """Immutable evidence references; never an execution or current-liveness grant."""

    run_id: UUID
    scope_path: Text
    scope_sha256: SHA256
    receipt_path: Text
    receipt_sha256: SHA256
    warmup: bool = False


class SimulationIncubationState(Contract):
    payload_kind: Literal["SIMULATION_INCUBATION_V1"] = "SIMULATION_INCUBATION_V1"
    session_id: UUID = Field(default_factory=uuid4)
    objective: Text
    plan: SimulationIncubationPlan
    stage: Literal["PREPARED", "LIVE_OBSERVED", "BASELINE_RECORDED", "EVALUATED", "BLOCKED"] = (
        "PREPARED"
    )
    live_runs: tuple[SimulationLiveReference, ...] = Field(
        default=(), max_length=8, exclude_if=lambda value: not value
    )
    benchmark_trial: SimulationBenchmarkTrial | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    observations: tuple[BenchmarkResult, ...] = Field(default=(), max_length=32)
    collections: tuple[AgentCollection, ...] = Field(default=(), max_length=32)
    comparison: ExperimentComparison | None = None
    adaptation_status: Literal["NOT_EVALUATED", "HOLD", "REJECTED", "MEASURED_IMPROVEMENT"] = (
        "NOT_EVALUATED"
    )
    reports: SessionAudit = Field(default_factory=SessionAudit)
    phase6a: Literal["BLOCKED / INCONCLUSIVE"] = "BLOCKED / INCONCLUSIVE"
