"""Windows observations do not substitute for WSL PSI or authorize execution."""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class WindowsMemoryProbe(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    protocol: Literal["WINDOWS_MEMORY_PROBE_V1"] = "WINDOWS_MEMORY_PROBE_V1"
    source: Literal["CIM_OS", "LEGACY_CIM_DIAGNOSTIC"]
    probe_id: str
    timestamp: AwareDatetime
    boot_id: str
    started_monotonic: float
    completed_monotonic: float
    duration_seconds: float = Field(ge=0)
    timeout_seconds: float = Field(gt=0, le=20)
    status: Literal["VALID", "TIMEOUT", "UNAVAILABLE", "INVALID", "CLEANUP_UNKNOWN"]
    process_returncode: int | None = None
    process_start_seconds: float | None = None
    first_response_seconds: float | None = None
    measurements: dict | None = None
    stages: list[dict] = Field(default_factory=list)
    cleanup: dict = Field(default_factory=dict)
    error: str | None = None
    execution_authority: Literal[False] = False
