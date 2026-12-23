"""Actual process identity at Stop, separate from completed-run cancellation."""

from typing import Literal

from pydantic import Field, JsonValue

from .base import SHA256, Contract


class LiveStopIdentity(Contract):
    pid: int = Field(gt=0, strict=True)
    start_ticks: int = Field(gt=0, strict=True)
    state: str = Field(min_length=1, max_length=1)
    monotonic: float = Field(ge=0, allow_inf_nan=False)


class StopDelivery(LiveStopIdentity):
    signal: Literal[15]
    syscall_succeeded: Literal[True]
    signal_requested_monotonic: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class StoppedAgent(Contract):
    pid: int = Field(gt=0, strict=True)
    exit_code: Literal[-15]
    monotonic: float = Field(ge=0, allow_inf_nan=False)
    process_group_empty: Literal[True]
    wait4: dict[str, JsonValue]
    processing_frames_before_stop: None = None
    scope: Literal["ORIGINAL_AGENT_PROCESS_STARTUP_STOP_NOT_FRAME_PROCESSING_PROOF"]


class StoppedMidAgent(StoppedAgent):
    processing_frames_before_stop: int = Field(ge=2, le=119, strict=True)
    scope: Literal["ORIGINAL_AGENT_ACTIVE_FRAME_LOOP_SIGTERM"]


class FrameProgress(Contract):
    pid: int = Field(gt=0, strict=True)
    start_ticks: int = Field(gt=0, strict=True)
    monotonic: float = Field(ge=0, allow_inf_nan=False)
    processed_frames: int = Field(ge=2, le=119, strict=True)
    frame_index: int = Field(ge=0, le=119, strict=True)
    line: int = Field(ge=1, strict=True)
    in_frame_loop: Literal[True]
    real_backend: Literal[True]
    source_sha256: SHA256
    phase_scope: Literal["ACTIVE_SOURCE_FRAME_LOOP_NOT_NATIVE_APPLY_INSTRUCTION"] = (
        "ACTIVE_SOURCE_FRAME_LOOP_NOT_NATIVE_APPLY_INSTRUCTION"
    )


class PartialResultRequest(Contract):
    exit_code: int = Field(strict=True)
    processed_frames: int | None = Field(default=None, ge=0, le=1800, strict=True)
    expected_frames: int = Field(default=120, ge=1, le=1800, strict=True)
    input_sha256: SHA256
