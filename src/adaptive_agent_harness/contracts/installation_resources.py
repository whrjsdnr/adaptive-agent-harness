"""Observed installation capacity, separate from Agent resource requirements."""

from typing import Literal

from pydantic import Field

from .base import Contract, Fact
from .profiles import HostProfile


class InstallationHostCapacity(Contract):
    host: HostProfile
    available_ram_bytes: Fact[int] = Field(default_factory=Fact)
    cgroup_memory_limit_bytes: Fact[int] = Field(default_factory=Fact)
    cgroup_memory_headroom_bytes: Fact[int] = Field(default_factory=Fact)
    cgroup_memory_unlimited: Fact[bool] = Field(default_factory=Fact)
    docker_ram_bytes: Fact[int] = Field(default_factory=Fact)
    docker_cpu_cores: Fact[int] = Field(default_factory=Fact)
    disk_free_bytes: Fact[int] = Field(default_factory=Fact)
    tmpfs_available: Fact[bool] = Field(default_factory=Fact)


class InstallationResourceAssessment(Contract):
    status: Literal["CAPACITY_POSSIBLE", "BLOCKED", "UNKNOWN"]
    reasons: tuple[str, ...]
    requested_ram_bytes: int
    requested_output_bytes: int
    persistent_candidate_bytes: int
    persistent_disk_space_sufficient: bool | None
    persistent_candidate_status: Literal["BLOCKED"] = "BLOCKED"
    persistent_blockers: tuple[str, ...] = (
        "HARD_DISK_QUOTA_BACKEND_NOT_VERIFIED",
        "UID_10001_PERSISTENT_WRITE_ACCESS_NOT_VERIFIED",
        "PERSISTENT_OUTPUT_CLEANUP_AND_NO_ACTIVATION_NOT_VERIFIED",
    )
    installation_authorized: Literal[False] = False
