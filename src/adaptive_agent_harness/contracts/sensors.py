"""Source-bound sensor contracts; declarations, observations and execution stay separate."""

from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from .base import SHA256, Contract, Fact, Text

Dimension = Annotated[int, Field(strict=True, gt=0, le=8192)]
Rate = Annotated[float, Field(gt=0, le=1000, allow_inf_nan=False)]
DataVerdict = Literal["DIRECT", "ADAPTABLE", "INCOMPATIBLE", "UNKNOWN"]
SensorKind = Literal["IMAGE", "CAMERA_INFO", "TELEMETRY", "VECTOR3"]


class SensorEndpoint(Contract):
    name: Text
    kind: SensorKind
    transport: Fact[Literal["ROS2_READ_ONLY", "FILE_VIDEO", "CAMERA"]] = Field(default_factory=Fact)
    message_type: Fact[Text] = Field(default_factory=Fact)
    topic: Fact[Text] = Field(default_factory=Fact)
    encoding: Fact[Text] = Field(default_factory=Fact)
    width: Fact[Dimension] = Field(default_factory=Fact)
    height: Fact[Dimension] = Field(default_factory=Fact)
    rate_hz: Fact[Rate] = Field(default_factory=Fact)
    reliability: Fact[Literal["BEST_EFFORT", "RELIABLE"]] = Field(default_factory=Fact)
    durability: Fact[Literal["VOLATILE", "TRANSIENT_LOCAL"]] = Field(default_factory=Fact)
    frame_id: Fact[Text] = Field(default_factory=Fact)
    coordinate_system: Fact[Text] = Field(default_factory=Fact)
    units: Fact[Text] = Field(default_factory=Fact)
    timestamp_source: Fact[Text] = Field(default_factory=Fact)
    synchronized: Fact[StrictBool] = Field(default_factory=Fact)
    calibration: Fact[StrictBool] = Field(default_factory=Fact)


class SensorRequirement(SensorEndpoint):
    required: StrictBool = True
    calibration_required: StrictBool = False
    allow_resize: StrictBool = False
    allow_throttle: StrictBool = False
    allow_ned_enu: StrictBool = False
    timeout_seconds: Fact[Rate] = Field(default_factory=Fact)
    schema_description: Fact[Text] = Field(default_factory=Fact)


class SensorProvision(SensorEndpoint):
    sensor: Fact[Text] = Field(default_factory=Fact)
    driver: Fact[Text] = Field(default_factory=Fact)
    available: Fact[StrictBool] = Field(default_factory=Fact)
    observation_run_id: Text | None = None


class DroneDataProfile(Contract):
    hardware_sha256: SHA256 | None = None
    inventory_complete: Fact[StrictBool] = Field(default_factory=Fact)
    sources: tuple[SensorProvision, ...] = Field(default=(), max_length=64)

    @model_validator(mode="after")
    def unique_sources(self):
        if len({s.name for s in self.sources}) != len(self.sources):
            raise ValueError("DUPLICATE_SENSOR_SOURCE")
        return self


class SensorCheck(Contract):
    field: Text
    verdict: DataVerdict
    reason: Text


class SensorBinding(Contract):
    requirement: Text
    source: Text | None = None
    required: StrictBool
    verdict: DataVerdict
    checks: tuple[SensorCheck, ...]
    transforms: tuple[Text, ...] = ()
    adapter_execution_verified: Literal[False] = False


class DataCompatibilityReport(Contract):
    agent_source_sha256: SHA256
    requirements_sha256: SHA256
    profile_sha256: SHA256
    verdict: DataVerdict
    bindings: tuple[SensorBinding, ...]
    evidence_scope: Literal["CONTRACT_COMPARISON_NOT_LIVE"] = "CONTRACT_COMPARISON_NOT_LIVE"
    execution_authority: Literal[False] = False
