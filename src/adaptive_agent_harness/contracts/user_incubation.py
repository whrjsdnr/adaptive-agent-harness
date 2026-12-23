"""Personal onboarding declarations; no declaration is a runtime attestation."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from .base import SHA256, Contract, Fact, PositiveInteger, Text
from .data import DataSchema
from .harness import ArtifactPath, BaseImage, ContainerPath, HostPath, SafeText, SourcePath
from .integration import OnboardedAgent
from .llm import SessionAudit
from .profiles import AgentProfile, OperationalRequirements, TargetProfile
from .sensors import DataCompatibilityReport, DroneDataProfile, SensorRequirement
from .user_world import UserWorldInspection

InputTransport = Literal["FILE_CLI", "JSONL_STDIN", "ROS2_READ_ONLY"]
OutputTransport = Literal["FILES", "JSONL_STDOUT", "JSON_DOCUMENT_STDOUT"]


class AgentRegistration(Contract):
    registration_id: UUID = Field(default_factory=uuid4)
    origin: Literal["USER", "FIXTURE"]
    kind: Literal["PYTHON", "ROS2", "CONTAINER"]
    source_root: HostPath
    entrypoint: SourcePath
    argv: tuple[SafeText, ...] = Field(min_length=1, max_length=32)
    image: BaseImage
    analysis: AgentProfile
    supplemental_files: dict[SourcePath, SHA256] = Field(default_factory=dict)
    input_topics: dict[SafeText, SafeText] = Field(default_factory=dict, max_length=64)
    input_transport: InputTransport | None = Field(default=None, exclude_if=lambda v: v is None)
    output_transport: OutputTransport | None = Field(default=None, exclude_if=lambda v: v is None)
    working_directory: Fact[ContainerPath] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    input_schema: DataSchema | None = None
    output_schema: DataSchema | None = None
    ros_distribution: Fact[Text] = Field(default_factory=Fact)
    npu_requirement: Fact[Text] = Field(default_factory=Fact)
    network_required: Fact[bool] = Field(default_factory=Fact)
    health: Fact[Text] = Field(default_factory=Fact)
    shutdown: Fact[Text] = Field(default_factory=Fact)
    source_complete: Fact[bool] = Field(default_factory=Fact)
    dependency_metadata: tuple[Text, ...] = Field(default=(), max_length=256)
    execution_verified: Literal[False] = False

    @model_validator(mode="after")
    def source_binding(self):
        if self.analysis.source.root != self.source_root:
            raise ValueError("ONBOARDING_ANALYSIS_ROOT_MISMATCH")
        files = self.analysis.source.file_hashes | self.supplemental_files
        if self.entrypoint not in files:
            raise ValueError("ONBOARDING_ENTRYPOINT_NOT_HASHED")
        return self


class HardwareRegistration(Contract):
    """Target facts are user declarations; observation requires separate evidence."""

    target: TargetProfile
    kernel: Fact[Text] = Field(default_factory=Fact)
    swap_bytes: Fact[int] = Field(default_factory=Fact)
    npu: Fact[Text] = Field(default_factory=Fact)
    sensors: tuple[Text, ...] = ()
    drivers: tuple[Text, ...] = ()
    ros_distribution: Fact[Text] = Field(default_factory=Fact)
    network: Fact[Text] = Field(default_factory=Fact)
    cpu_frequency_hz: Fact[PositiveInteger] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    container_runtime: Fact[Text] | None = Field(default=None, exclude_if=lambda v: v is None)
    dds: Fact[Text] | None = Field(default=None, exclude_if=lambda v: v is None)
    power_budget_watts: Fact[float] | None = Field(default=None, exclude_if=lambda v: v is None)
    actual_device_verified: Literal[False] = False

    @model_validator(mode="after")
    def positive_hardware_quantities(self):
        for fact in (self.cpu_frequency_hz, self.power_budget_watts):
            if fact is not None and fact.value is not None and fact.value <= 0:
                raise ValueError("POSITIVE_HARDWARE_QUANTITY_REQUIRED")
        return self


class IncubationProject(Contract):
    payload_kind: Literal["USER_INCUBATION_V1"] = "USER_INCUBATION_V1"
    session_id: UUID = Field(default_factory=uuid4)
    project_root: HostPath
    workspace_root: HostPath
    objective: SafeText
    agent: AgentRegistration | None = None
    hardware: HardwareRegistration | None = None
    harness: OnboardedAgent | None = None
    sensor_requirements: tuple[SensorRequirement, ...] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    data_profile: DroneDataProfile | None = Field(default=None, exclude_if=lambda v: v is None)
    data_bindings: dict[Text, Text] | None = Field(default=None, exclude_if=lambda v: v is None)
    data_compatibility: DataCompatibilityReport | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    world: UserWorldInspection | None = None
    world_origin: Literal["USER", "VERIFIED_DEFAULT"] | None = None
    simulation_state_path: Text | None = None
    simulation_review_path: Text | None = None
    vision_input_plan_path: Text | None = Field(default=None, exclude_if=lambda v: v is None)
    vision_output_validation_path: Text | None = Field(default=None, exclude_if=lambda v: v is None)
    porting_manifest_path: Text | None = None
    adaptation_plan_path: Text | None = Field(default=None, exclude_if=lambda v: v is None)
    artifacts: dict[ArtifactPath, SHA256] = Field(default_factory=dict)
    reports: SessionAudit = Field(default_factory=SessionAudit)
    execution_authority: Literal[False] = False
    phase6a: Literal["BLOCKED / INCONCLUSIVE"] = "BLOCKED / INCONCLUSIVE"


class AgentRegistrationInput(Contract):
    """Explicit Agent contract, populated by flags or the existing TUI."""

    origin: Literal["USER", "FIXTURE"] = "USER"
    kind: Literal["PYTHON", "ROS2", "CONTAINER"]
    source_root: HostPath
    entrypoint: SourcePath
    argv: tuple[SafeText, ...] = Field(min_length=1, max_length=32)
    image: BaseImage
    requirements: OperationalRequirements = Field(default_factory=OperationalRequirements)
    input_topics: dict[SafeText, SafeText] = Field(default_factory=dict, max_length=64)
    input_transport: InputTransport | None = Field(default=None, exclude_if=lambda v: v is None)
    output_transport: OutputTransport | None = Field(default=None, exclude_if=lambda v: v is None)
    working_directory: Fact[ContainerPath] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    resource_files: tuple[SourcePath, ...] = Field(default=(), max_length=128)
    excluded_directories: tuple[SafeText, ...] = Field(default=(), max_length=32)
    input_schema: DataSchema | None = None
    output_schema: DataSchema | None = None
    ros_distribution: Fact[Text] = Field(default_factory=Fact)
    npu_requirement: Fact[Text] = Field(default_factory=Fact)
    network_required: Fact[bool] = Field(default_factory=Fact)
    health: Fact[Text] = Field(default_factory=Fact)
    shutdown: Fact[Text] = Field(default_factory=Fact)
    source_complete: Fact[bool] = Field(default_factory=Fact)
