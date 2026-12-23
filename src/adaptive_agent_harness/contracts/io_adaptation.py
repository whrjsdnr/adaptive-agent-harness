"""Storage-bound offline I/O hypotheses; these records never grant execution."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .base import SHA256, content_hash


class MemoryCapacityBinding(BaseModel):
    """Explicit proposal, effective only inside a newly approved exact contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    source: Literal["/proc/meminfo:MemTotal:kB*1024"] = "/proc/meminfo:MemTotal:kB*1024"
    reference_bytes: int = Field(strict=True, gt=0)
    maximum_delta_bytes: int = Field(strict=True, ge=0, le=65536)
    resource_preflight_required: Literal[True] = True


class StorageProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    protocol: Literal["OBSERVED_STORAGE_PROFILE_V1", "OBSERVED_STORAGE_PROFILE_V2"] = (
        "OBSERVED_STORAGE_PROFILE_V1"
    )
    identity: dict
    observations: dict
    hardware: dict
    memory_capacity: MemoryCapacityBinding | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    attribution: Literal["HOST_GLOBAL_NOT_AAH_CAUSALITY"] = "HOST_GLOBAL_NOT_AAH_CAUSALITY"

    @property
    def fingerprint(self) -> str:
        # Free space, counters and PSI vary. Only actual mount/root identity is stable.
        return content_hash(self.identity)

    @property
    def hardware_fingerprint(self) -> str:
        if self.protocol == "OBSERVED_STORAGE_PROFILE_V2":
            return content_hash({"protocol": self.protocol, "hardware": self.hardware})
        return content_hash(self.hardware)

    @model_validator(mode="after")
    def memory_binding_is_explicit(self):
        if self.protocol == "OBSERVED_STORAGE_PROFILE_V1":
            if self.memory_capacity is not None:
                raise ValueError("LEGACY_PROFILE_CANNOT_ALLOW_MEMORY_VARIATION")
        elif (
            self.memory_capacity is None
            or "ram_total_bytes" in self.hardware
            or not {"architecture", "kernel", "os", "cpu_count", "cpu_quota", "python_abi"}
            <= self.hardware.keys()
            or any(self.hardware[key] is None for key in self.hardware)
            or type(self.observations.get("ram_total_bytes")) is not int
            or self.observations["ram_total_bytes"] != self.memory_capacity.reference_bytes
        ):
            raise ValueError("DYNAMIC_MEMORY_PROFILE_REQUIRES_EXPLICIT_CAPACITY_AND_ABI")
        return self


class IOStrategy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    chunk_bytes: int = Field(default=1048576, ge=65536, le=4194304)
    hash_buffer_bytes: int = Field(default=1048576, ge=65536, le=4194304)
    checkpoint_files: int = Field(default=64, ge=1, le=1024)
    parallel_files: int = Field(default=1, ge=1, le=4)
    stream_bytes_per_second: int = Field(default=4194304, ge=1048576, le=8388608)
    wait_seconds: int = Field(default=60, ge=0, le=300)
    fsync: Literal["FULL_FILE_AND_DIRECTORY", "CHECKPOINT_ONLY"] = "FULL_FILE_AND_DIRECTORY"
    resume: Literal["VERIFY_AND_COPY", "REEXTRACT", "HARDLINK"] = "VERIFY_AND_COPY"
    location: Literal["BOUND_LOCAL_ROOT", "WINDOWS_MOUNT_CANDIDATE"] = "BOUND_LOCAL_ROOT"
    scheduling: Literal["SERIAL", "IDLE_SLOT"] = "SERIAL"
    pressure: Literal["STRICT_2", "BOUNDED_WAIT_2", "DURATION_2", "HOST_AND_WORKER_2"] = (
        "BOUNDED_WAIT_2"
    )

    pause_budget_seconds: int = Field(
        default=120, strict=True, ge=120, le=900, exclude_if=lambda v: v == 120
    )
    single_pause_seconds: int = Field(
        default=60, strict=True, ge=60, le=300, exclude_if=lambda v: v == 60
    )

    def controls(self) -> dict:
        return {"io_" + k: v for k, v in self.model_dump().items()}

    @classmethod
    def from_controls(cls, controls: dict) -> "IOStrategy":
        return cls.model_validate({k[3:]: v for k, v in controls.items() if k.startswith("io_")})

    @property
    def supported(self) -> bool:
        return (
            self.checkpoint_files == 64
            and self.parallel_files == 1
            and self.fsync == "FULL_FILE_AND_DIRECTORY"
            and self.resume == "VERIFY_AND_COPY"
            and self.location == "BOUND_LOCAL_ROOT"
            and self.scheduling == "SERIAL"
            and self.pressure == "BOUNDED_WAIT_2"
            and self.wait_seconds in {60, 120, 300}
        )


class IOBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    storage_sha256: SHA256
    hardware_sha256: SHA256
    candidate_sha256: SHA256
    strategy_sha256: SHA256


class IOSample(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    at: float = Field(ge=0)
    io_full: float = Field(ge=0, le=100)
    memory_full: float = Field(ge=0, le=100)
    memory_some: float = Field(ge=0, le=100)
    available_bytes: int = Field(ge=0)
    oom: int = Field(ge=0)
    observer_alive: bool | None = None
    supervisor_alive: bool | None = None
    audit_ok: bool | None = None
    checkpoint_ok: bool | None = None
    phase: Literal["RUNNING", "PAUSED", "PREFLIGHT"] = Field(
        default="RUNNING", exclude_if=lambda v: v == "RUNNING"
    )
    recent_memory_full: float = Field(default=0, ge=0, exclude_if=lambda v: v == 0)
    deadline_expired: bool = False
    approval_expired: bool = False


class ProcessObservation(BaseModel):
    """One source's evidence, never an interpolated heartbeat from another role."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    source: Literal["WORKER", "OBSERVER", "SUPERVISOR"]
    timestamp: float = Field(ge=0)
    sequence: int = Field(strict=True, ge=1)
    validity: Literal["VALID", "MISSING", "INVALID"]
    missing_sample_reason: str | None = None
    psi_window: Literal["AVG10", "TOTAL_DELTA", "MIXED_EXPLICIT", "UNKNOWN"]
    process_state: str | None = None
    measurements: dict
    evidence_sha256: SHA256

    @model_validator(mode="after")
    def missing_is_not_a_measurement(self):
        if self.validity != "VALID" and (
            not self.missing_sample_reason or self.measurements or self.process_state is not None
        ):
            raise ValueError("MISSING_OBSERVATION_MUST_NOT_FABRICATE_MEASUREMENTS")
        if self.validity == "VALID" and self.missing_sample_reason is not None:
            raise ValueError("VALID_OBSERVATION_HAS_MISSING_REASON")
        if self.validity == "VALID" and not self.measurements:
            raise ValueError("VALID_OBSERVATION_REQUIRES_MEASUREMENTS")
        return self


class IOAdaptationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    profile: StorageProfile
    agent_source_sha256: SHA256
    target_hardware_sha256: SHA256
    samples: tuple[IOSample, ...] = Field(min_length=1, max_length=4000)
    source_evidence_sha256: SHA256
    payload_bytes: int = Field(ge=0)
    payload_files: int = Field(ge=0)
    maximum_seconds: int = Field(default=1800, gt=0, le=1800)
    resume_verified: bool | None
    evidence_scope: Literal["STATIC_EVIDENCE", "OFFLINE_FIXTURE"] = "STATIC_EVIDENCE"

    materialization_trace: bool = Field(default=False, exclude_if=lambda v: not v)
    # Independently recorded terminal elapsed time, not an invented final Host sample.
    terminal_pause_seconds: float | None = Field(
        default=None, ge=0, le=1800, allow_inf_nan=False, exclude_if=lambda v: v is None
    )
    observations: tuple[ProcessObservation, ...] = Field(
        default=(), max_length=16000, exclude_if=lambda v: not v
    )
    terminal_total_pause_seconds: float | None = Field(
        default=None, ge=0, le=1800, allow_inf_nan=False, exclude_if=lambda v: v is None
    )
    terminal_observed_at: float | None = Field(
        default=None, ge=0, allow_inf_nan=False, exclude_if=lambda v: v is None
    )
    terminal_evidence_sha256: SHA256 | None = Field(default=None, exclude_if=lambda v: v is None)

    @property
    def tail_pressure_seconds(self) -> float:
        if self.samples[-1].io_full <= 2:
            return 0.0
        start = self.samples[-1].at
        for row in reversed(self.samples):
            if row.io_full <= 2:
                break
            start = row.at
        return self.samples[-1].at - start

    @model_validator(mode="after")
    def ordered(self):
        terminal = (
            self.terminal_total_pause_seconds,
            self.terminal_observed_at,
            self.terminal_evidence_sha256,
        )
        if any(v is not None for v in terminal):
            if (
                any(v is None for v in terminal)
                or not self.materialization_trace
                or self.terminal_pause_seconds is None
                or self.terminal_observed_at < self.samples[-1].at
                or self.terminal_total_pause_seconds < self.terminal_pause_seconds
                or self.terminal_total_pause_seconds
                > self.terminal_observed_at - self.samples[0].at
            ):
                raise ValueError("TERMINAL_TOTAL_PAUSE_EVIDENCE_BINDING")
        for source in ("WORKER", "OBSERVER", "SUPERVISOR"):
            records = [r for r in self.observations if r.source == source]
            if any(
                b.sequence <= a.sequence or b.timestamp <= a.timestamp
                for a, b in zip(records, records[1:], strict=False)
            ):
                raise ValueError("SOURCE_OBSERVATIONS_NOT_MONOTONIC")
        if self.terminal_pause_seconds is not None and (
            not self.materialization_trace or self.samples[-1].phase != "PAUSED"
        ):
            raise ValueError("TERMINAL_PAUSE_REQUIRES_CENSORED_MATERIALIZATION")
        if any(b.at <= a.at for a, b in zip(self.samples, self.samples[1:], strict=False)):
            raise ValueError("IO_TRACE_NOT_MONOTONIC")
        return self


IO_CONTROLS = set(IOStrategy().controls()) | {
    "io_pause_budget_seconds",
    "io_single_pause_seconds",
}
IO_STRING_CONTROLS = {"io_fsync", "io_resume", "io_location", "io_scheduling", "io_pressure"}
