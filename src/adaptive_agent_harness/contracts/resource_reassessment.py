"""Environment-bound offline policy hypotheses; never execution authority."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ResourcePolicyCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    protocol: Literal["OFFLINE_PSI_REPLAY_CANDIDATE_V1"] = "OFFLINE_PSI_REPLAY_CANDIDATE_V1"
    environment_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    hardware_profile_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    minimum_available_bytes: int = Field(default=3 * 1024**3, ge=3 * 1024**3)
    maximum_tree_rss_bytes: int = Field(default=3 * 1024**3, gt=0, le=3 * 1024**3)
    warning_percent: float = Field(default=5, gt=0, le=10)
    pause_percent: float = Field(default=10, ge=5, le=10)
    halt_percent: Literal[10, 20] = 10
    sustained_pause_seconds: Literal[0, 15] = 0
    recovery_percent: float = Field(default=2, ge=0, le=5)
    recovery_seconds: Literal[3] = 3
    execution_authority: Literal[False] = False


def policy_candidates(
    environment_sha256: str,
    *,
    hardware_profile_sha256=None,
    minimum_available_bytes=3 * 1024**3,
    maximum_tree_rss_bytes=3 * 1024**3,
):
    context = dict(
        environment_sha256=environment_sha256,
        hardware_profile_sha256=hardware_profile_sha256,
        minimum_available_bytes=minimum_available_bytes,
        maximum_tree_rss_bytes=maximum_tree_rss_bytes,
    )
    return {
        "A_IMMEDIATE_10": ResourcePolicyCandidate(**context),
        "B_WARN_5_PAUSE_10_HALT_20": ResourcePolicyCandidate(**context, halt_percent=20),
        "C_PAUSE_10_SUSTAINED_15S_EMERGENCY_20": ResourcePolicyCandidate(
            **context, halt_percent=20, sustained_pause_seconds=15
        ),
    }
