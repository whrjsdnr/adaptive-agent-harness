"""Exact Docker execution envelope around the historical source-build plan."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field

from .base import SHA256, Contract
from .harness import HostPath, SafeText
from .wheel_build import SourceBuildPlan, SourceBuildResult
from .wheel_policy import PthExceptionApproval


class BuildSandbox(Contract):
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    docker_binary: HostPath
    docker_sha256: SHA256
    python_version: str = Field(default="3.12.15", pattern=r"^3\.12\.[0-9]+$")
    endpoint: Literal["unix:///var/run/docker.sock"] = "unix:///var/run/docker.sock"
    cpu_cores: float = Field(default=1.0, gt=0, le=4)
    ram_bytes: int = Field(default=512 * 1024**2, ge=64 * 1024**2, le=8 * 1024**3)
    pids: int = Field(default=16, ge=8, le=64)
    timeout_seconds: int = Field(default=120, gt=0, le=600)
    output_bytes: int = Field(default=128 * 1024**2, gt=0, le=128 * 1024**2)
    log_bytes: int = Field(default=65536, gt=0, le=65536)
    cpu_seconds: int = Field(default=60, gt=0, le=600)
    address_space_bytes: int = Field(default=2 * 1024**3, ge=128 * 1024**2, le=8 * 1024**3)
    user: Literal["10001:10001"] = "10001:10001"
    network: Literal["none"] = "none"
    privileged: Literal[False] = False


class SecureSourceBuildPlan(Contract):
    build: SourceBuildPlan
    product_policy_sha256: SHA256 | None = Field(default=None, exclude_if=lambda v: v is None)
    sandbox: BuildSandbox
    backend_member: str
    backend_sha256: SHA256
    runtime_implementation_sha256: SHA256
    mode: Literal["PINNED_BACKEND_BINARY_NO_INSTALL", "HATCHLING_PEP517_NO_INSTALL"] = (
        "PINNED_BACKEND_BINARY_NO_INSTALL"
    )
    argv: tuple[SafeText, ...] = (
        "/backend/uv-build",
        "build-wheel",
        "/output",
    )


class PthTrialPlan(Contract):
    exception: PthExceptionApproval
    sandbox: BuildSandbox
    wheel_filename: str
    wheel_size_bytes: int = Field(gt=0, le=4 * 1024**3)
    expected_meta_path_added: tuple[str, ...]
    expected_meta_path_removed: tuple[str, ...] = ()
    runtime_implementation_sha256: SHA256
    operation: Literal["ISOLATED_ONE_PTH_STARTUP_TRIAL"] = "ISOLATED_ONE_PTH_STARTUP_TRIAL"


class PthTrialApproval(Contract):
    approval_id: UUID = Field(default_factory=uuid4)
    approved_by: SafeText
    expires_at: AwareDatetime
    plan_sha256: SHA256
    operation: Literal["ISOLATED_ONE_PTH_STARTUP_TRIAL"] = "ISOLATED_ONE_PTH_STARTUP_TRIAL"


class WheelFailureEvidence(Contract):
    wheel_sha256: SHA256
    size_bytes: int = Field(gt=0)
    validator_sha256: SHA256
    stage: Literal["ARTIFACT_VALIDATION", "PROJECT_METADATA"]
    field_matches: dict[str, bool] = Field(default_factory=dict, max_length=3)
    expected_sha256: dict[str, SHA256] = Field(default_factory=dict, max_length=3)
    actual_sha256: dict[str, SHA256] = Field(default_factory=dict, max_length=3)


class SecureBuildResult(Contract):
    attempt_id: UUID
    approval_id: UUID
    execution_plan_sha256: SHA256
    result: SourceBuildResult
    backend_exit_code: int | None = None
    container_exit_code: int | None = None
    timeout: bool = False
    oom_killed: bool | None = None
    cleanup_verified: bool | None = None
    separate_user_namespace_observed: bool | None = None
    probe_checks: dict[str, bool] = Field(default_factory=dict)
    stdout: str = ""
    stderr: str = ""
    logs_truncated: bool = False
    artifact_path: HostPath | None = None
    failure_evidence: WheelFailureEvidence | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
