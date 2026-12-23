"""Simulation capture/replay evidence; no old session grants or synthetic Live claims."""

from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from .base import SHA256, Contract, Text, content_hash

Nonnegative = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class SimulationBenchmarkPlan(Contract):
    plan_id: UUID = Field(default_factory=uuid4)
    fixture_sha256: SHA256
    measurement_sha256: SHA256
    image_id: Literal["sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b"]
    capture_receipt_sha256: SHA256 | None = None
    input_sha256: SHA256 | None = None
    baseline_affinity: tuple[int, ...] = (0, 1)
    adapted_affinity: tuple[int, ...] = (0, 1)
    variable: Literal["RAM_BUDGET"] = "RAM_BUDGET"
    baseline_ram_bytes: Literal[3221225472] = 3221225472
    adapted_ram_bytes: Literal[2147483648] = 2147483648
    blocks: Literal[5] = 5
    rounds: Literal[256] = 256
    bootstrap_samples: Literal[2000] = 2000
    max_containers: Literal[23] = 23
    max_session_seconds: Literal[1800] = 1800
    cpu_cores: Literal[2] = 2
    ram_bytes: Literal[3221225472] = 3221225472
    pids: Literal[128] = 128
    network: Literal["none"] = "none"
    runtime_schema: Literal["CAPTURE_ONLINE_THEN_FIXED_REPLAY"] = "CAPTURE_ONLINE_THEN_FIXED_REPLAY"

    @model_validator(mode="after")
    def binding(self):
        if self.baseline_affinity != (0, 1) or self.adapted_affinity != (0, 1):
            raise ValueError("SIMULATION_SINGLE_VARIABLE_REQUIRED")
        if (self.input_sha256 is None) != (self.capture_receipt_sha256 is None):
            raise ValueError("SIMULATION_CAPTURE_BINDING_INCOMPLETE")
        return self

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))


class SimulationBenchmarkRun(Contract):
    run_id: UUID
    plan_sha256: SHA256
    input_sha256: SHA256
    fixture_sha256: SHA256
    arm: Literal["A", "B"]
    order: int = Field(ge=0, le=21)
    evidence: Literal["SIMULATED", "MEASURED"]
    started_monotonic: Nonnegative
    finished_monotonic: Nonnegative
    processing_mean_seconds: Nonnegative
    processing_p95_seconds: Nonnegative
    processing_wall_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    processed: int = Field(gt=0, le=262144, strict=True)
    output_sha256: SHA256
    final_cpu_seconds: Nonnegative | None = None
    lifetime_rss_bytes: int | None = Field(default=None, gt=0)
    sampled_rss_swap_bytes: int | None = Field(default=None, gt=0)
    lifetime_rss_swap_bytes: int | None = Field(default=None, gt=0)
    container_cpu_percent_peak: Nonnegative | None = None
    container_memory_sampled_peak_bytes: Nonnegative | None = None
    swap_disabled_kernel_verified: bool = False
    queue_capacity: int = Field(gt=0)
    queue_peak: int = Field(ge=0)
    queue_drops: int = Field(ge=0)
    invalid_outputs: int = Field(ge=0)
    exit_code: int
    timeout: bool
    cleanup_verified: bool
    audit_verified: bool
    policy_verified: bool
    core_fit: bool
    receipt_path: Text
    receipt_sha256: SHA256

    @model_validator(mode="after")
    def times(self):
        if (
            self.finished_monotonic < self.started_monotonic
            or self.queue_peak > self.queue_capacity
        ):
            raise ValueError("SIMULATION_BENCHMARK_TIME_OR_QUEUE_INVALID")
        if self.lifetime_rss_swap_bytes is not None and (
            not self.swap_disabled_kernel_verified
            or self.lifetime_rss_swap_bytes != self.lifetime_rss_bytes
        ):
            raise ValueError("SIMULATION_LIFETIME_MEMORY_UNPROVEN")
        return self


class SimulationBenchmarkTrial(Contract):
    plan: SimulationBenchmarkPlan
    runs: tuple[SimulationBenchmarkRun, ...] = Field(default=(), max_length=22)
    status: Literal["PREPARED", "COMPLETED", "FAILED"] = "PREPARED"
