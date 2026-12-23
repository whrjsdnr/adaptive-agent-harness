"""Phase17-R1 evidence contracts. Plans and simulated tests grant no execution rights."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import SHA256, Contract


class EdgeBenchmarkPlan(Contract):
    source_sha256: SHA256
    input_sha256: SHA256
    image_id: SHA256
    dependency_lock_sha256: SHA256
    measurement_sha256: SHA256
    baseline_configuration_sha256: SHA256
    candidate_configuration_sha256: SHA256
    candidate_evidence_sha256: SHA256
    blocks: Literal[5] = 5
    warmups: Literal[2] = 2
    bootstrap_samples: Literal[2000] = 2000
    bootstrap_seed: Literal[0] = 0
    minimum_improvement: Literal[0.05] = 0.05
    maximum_cv: Literal[0.10] = 0.10
    frames: Literal[120] = 120
    resolution: tuple[Literal[384], Literal[288]] = (384, 288)
    fps: Literal[30] = 30
    baseline_ram_bytes: Literal[3221225472] = 3221225472
    candidate_ram_bytes: int = Field(ge=2147483648, le=3221225472, strict=True)
    latency_scope: Literal["AGENT_PROCESS_START_TO_REAP"] = "AGENT_PROCESS_START_TO_REAP"
    memory_scope: Literal["CHILD_WAIT4_RSS_WITH_KERNEL_SWAP_DISABLED"] = (
        "CHILD_WAIT4_RSS_WITH_KERNEL_SWAP_DISABLED"
    )

    @model_validator(mode="after")
    def distinct_candidate(self):
        if self.baseline_configuration_sha256 == self.candidate_configuration_sha256:
            raise ValueError("EDGE_CANDIDATE_IDENTICAL")
        return self


class EdgeBenchmarkRecord(Contract):
    run_id: UUID
    order: int = Field(ge=0, le=21, strict=True)
    arm: Literal["A", "B"]
    block: int | None = Field(default=None, ge=0, le=4, strict=True)
    warmup: bool = Field(strict=True)
    evidence: Literal["MEASURED", "SIMULATED"]
    source_sha256: SHA256
    input_sha256: SHA256
    image_id: SHA256
    dependency_lock_sha256: SHA256
    measurement_sha256: SHA256
    configuration_sha256: SHA256
    receipt_sha256: SHA256
    # Functional digest must be computed by the Collector's reviewed projection;
    # raw output digests still retain run IDs, timestamps and measured durations.
    functional_output_sha256: SHA256 | None = None
    raw_output_sha256: SHA256 | None = None
    started_monotonic: float = Field(ge=0)
    completed_monotonic: float = Field(ge=0)
    wall_seconds: float | None = Field(default=None, gt=0)
    cpu_seconds_final: float | None = Field(default=None, ge=0)
    lifetime_peak_rss_bytes: int | None = Field(default=None, gt=0, strict=True)
    lifetime_peak_rss_swap_bytes: int | None = Field(default=None, gt=0, strict=True)
    kernel_swap_disabled: bool | None = None
    processed_frames: int | None = Field(default=None, ge=0, strict=True)
    queue_drops: int | None = Field(default=None, ge=0, strict=True)
    storage_bytes: int | None = Field(default=None, ge=0, strict=True)
    frame_latency_p50_seconds: float | None = Field(default=None, ge=0)
    frame_latency_p95_seconds: float | None = Field(default=None, ge=0)
    frame_latency_observations: int | None = Field(default=None, ge=0, strict=True)
    exit_code: int | None = None
    timed_out: bool | None = None
    oom: bool | None = None
    output_schema_verified: bool = False
    resource_limits_verified: bool = False
    audit_verified: bool = False
    independent_restore_verified: bool = False
    cleanup_verified: bool = False

    @model_validator(mode="after")
    def timing(self):
        if self.completed_monotonic < self.started_monotonic:
            raise ValueError("EDGE_BENCHMARK_TIME_REVERSED")
        if (
            self.wall_seconds is not None
            and abs(self.completed_monotonic - self.started_monotonic - self.wall_seconds) > 0.001
        ):
            raise ValueError("EDGE_BENCHMARK_INTERVAL_MISMATCH")
        return self
