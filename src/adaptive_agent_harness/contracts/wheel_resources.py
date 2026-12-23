"""Exact opt-in resource contract for inert payload placement, never Runtime trust."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .base import content_hash
from .io_adaptation import IOBinding, IOStrategy


class PayloadResourcePolicy(BaseModel):
    """Opt-in contract, included in environment, recovery and exact approval subjects."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    protocol: Literal["FILE_BOUNDARY_RESOURCE_CONTROL_V1"] = "FILE_BOUNDARY_RESOURCE_CONTROL_V1"
    sample_seconds: Literal[0.5] = 0.5
    preflight_seconds: Literal[10] = 10
    maximum_readiness_wait_seconds: Literal[0, 60, 120, 300] = 0
    warning_full_percent: Literal[5] = 5
    warning_some_percent: Literal[10] = 10
    resume_full_percent: Literal[2] = 2
    resume_some_percent: Literal[5] = 5
    warning_io_full_percent: Literal[10] = 10
    resume_io_full_percent: Literal[2] = 2
    memory_profile: Literal["LEGACY10", "INERT_DEV_TEST_C20"] = "LEGACY10"
    pause_full_percent: Literal[5, 10] = 5
    hard_full_percent: Literal[10, 20] = 10
    sustained_full_pressure_seconds: Literal[0, 15] = 0
    healthy_seconds: Literal[3] = 3
    maximum_pause_seconds: int = Field(default=60, strict=True, ge=60, le=300)
    maximum_total_pause_seconds: int = Field(default=120, strict=True, ge=120, le=900)
    files_per_batch: Literal[8] = 8
    batch_wait_seconds: Literal[0.05] = 0.05
    stream_chunk_bytes: Literal[1048576] = 1048576
    checkpoint_every_files: Literal[64] = 64
    cooperative_io: Literal[False, True] = False
    maximum_stream_bytes_per_second: Literal[0, 1048576, 2097152, 4194304, 8388608] = 0
    io_strategy: IOStrategy | None = Field(default=None, exclude_if=lambda v: v is None)
    io_binding: IOBinding | None = Field(default=None, exclude_if=lambda v: v is None)
    extends_session_budget: Literal[False] = False
    independent_io_observation: Literal[False, True] = False
    maximum_io_seconds: Literal[30] = 30

    @model_validator(mode="after")
    def exact_profile(self):
        if (self.io_strategy is None) != (self.io_binding is None):
            raise ValueError("IO_STRATEGY_EXACT_BINDING_REQUIRED")
        if self.io_strategy is not None:
            if (
                not self.io_strategy.supported
                or not self.independent_io_observation
                or not self.cooperative_io
                or self.io_binding.strategy_sha256 != content_hash(self.io_strategy.model_dump())
                or self.io_strategy.stream_bytes_per_second != self.maximum_stream_bytes_per_second
                or self.io_strategy.checkpoint_files != self.checkpoint_every_files
                or self.io_strategy.wait_seconds != self.maximum_readiness_wait_seconds
            ):
                raise ValueError("IO_STRATEGY_RUNTIME_POLICY_BINDING")
        elif self.maximum_stream_bytes_per_second not in {
            0,
            4194304,
            8388608,
        } or self.maximum_readiness_wait_seconds not in {0, 60}:
            raise ValueError("IO_STRATEGY_EXACT_BINDING_REQUIRED")
        if self.maximum_total_pause_seconds != (
            self.io_strategy.pause_budget_seconds if self.io_strategy is not None else 120
        ):
            raise ValueError("WAIT_BUDGET_EXACT_IO_BINDING_REQUIRED")
        if (
            self.maximum_pause_seconds
            != (self.io_strategy.single_pause_seconds if self.io_strategy is not None else 60)
            or self.maximum_pause_seconds > self.maximum_total_pause_seconds
        ):
            raise ValueError("SINGLE_PAUSE_EXACT_IO_BINDING_REQUIRED")
        actual = (
            self.hard_full_percent,
            self.pause_full_percent,
            self.sustained_full_pressure_seconds,
        )
        expected = (10, 5, 0) if self.memory_profile == "LEGACY10" else (20, 10, 15)
        if actual != expected or (
            self.memory_profile != "LEGACY10"
            and self.maximum_readiness_wait_seconds
            not in ({60, 120, 300} if self.io_binding else {60})
        ):
            raise ValueError("PAYLOAD_MEMORY_PROFILE_EXACT_FIELDS_REQUIRED")
        if self.cooperative_io:
            if (
                self.memory_profile != "INERT_DEV_TEST_C20"
                or self.maximum_stream_bytes_per_second
                not in (
                    {1048576, 2097152, 4194304, 8388608}
                    if self.io_strategy is not None
                    else {4194304, 8388608}
                )
            ):
                raise ValueError("PAYLOAD_COOPERATIVE_IO_EXACT_POLICY_REQUIRED")
        elif self.maximum_stream_bytes_per_second:
            raise ValueError("PAYLOAD_COOPERATIVE_IO_EXACT_POLICY_REQUIRED")
        return self
