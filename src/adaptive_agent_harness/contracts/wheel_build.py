"""Static source-build and installation review contracts; no execution authority."""

from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract, Fact, content_hash
from .environment import CompatibilityTarget, WheelArtifact
from .harness import HostPath, SafeText, SourcePath


class SourceBuildBudget(Contract):
    timeout_seconds: int = Field(default=120, gt=0, le=600, strict=True)
    cpu_seconds: int = Field(default=60, gt=0, le=600, strict=True)
    address_space_bytes: int = Field(default=2 * 1024**3, gt=0, le=8 * 1024**3, strict=True)
    output_bytes: int = Field(default=128 * 1024**2, gt=0, le=1024**3, strict=True)
    max_source_bytes: int = Field(default=64 * 1024**2, gt=0, le=256 * 1024**2, strict=True)
    max_files: int = Field(default=10000, gt=0, le=20000, strict=True)
    max_processes: int = Field(default=16, gt=0, le=64, strict=True)
    max_runs: Literal[1] = 1


class SourceSnapshot(Contract):
    name: SafeText
    version: SafeText
    root: HostPath
    files: dict[SourcePath, SHA256] = Field(min_length=1, max_length=20000)
    inventory_sha256: SHA256

    @model_validator(mode="after")
    def inventory(self) -> Self:
        if content_hash(self.files) != self.inventory_sha256 or "pyproject.toml" not in self.files:
            raise ValueError("SOURCE_INVENTORY_DIGEST_MISMATCH")
        return self


class SourceBuildRequest(Contract):
    backend_identifier: Literal["uv_build", "hatchling.build"] = Field(
        default="uv_build", exclude_if=lambda v: v == "uv_build"
    )
    backend_dependencies: tuple[WheelArtifact, ...] = Field(
        default=(), max_length=4, exclude_if=lambda v: not v
    )
    source: SourceSnapshot
    backend: WheelArtifact
    backend_root: HostPath
    interpreter: HostPath
    interpreter_sha256: SHA256
    installer: HostPath
    installer_sha256: SHA256
    output_root: HostPath
    target: CompatibilityTarget
    budget: SourceBuildBudget = Field(default_factory=SourceBuildBudget)
    network: Literal["none"] = "none"
    privileged: Literal[False] = False
    original_writable: Literal[False] = False
    # venv is not a filesystem/network/resource sandbox.
    sandbox_verification: Fact[bool] = Field(default_factory=Fact)


class BuildCommand(Contract):
    argv: tuple[SafeText, ...] = Field(min_length=1)
    cwd: HostPath
    timeout_seconds: int = Field(gt=0, le=600)
    execution_scope: Literal["FUTURE_VERIFIED_BUILD_SANDBOX"] = "FUTURE_VERIFIED_BUILD_SANDBOX"


class SourceBuildPlan(Contract):
    plan_id: UUID = Field(default_factory=uuid4)
    request: SourceBuildRequest
    request_sha256: SHA256
    expected_payload: dict[SourcePath, SHA256]
    commands: tuple[BuildCommand, ...]
    environment: dict[SafeText, SafeText]
    blockers: tuple[SafeText, ...] = ()
    permission: Literal["UNPRIVILEGED_BUILD_ONLY"] = "UNPRIVILEGED_BUILD_ONLY"
    execute_implemented: Literal[False] = False

    @model_validator(mode="after")
    def binding(self) -> Self:
        if content_hash(self.request.model_dump(mode="json")) != self.request_sha256:
            raise ValueError("BUILD_REQUEST_DIGEST_MISMATCH")
        expected = {n[4:]: h for n, h in self.request.source.files.items() if n.startswith("src/")}
        if self.expected_payload != expected or not expected:
            raise ValueError("BUILD_PAYLOAD_NOT_BOUND_TO_SOURCE")
        return self


class SourceBuildApproval(Contract):
    approval_id: UUID = Field(default_factory=uuid4)
    approved_by: SafeText
    expires_at: AwareDatetime
    plan_sha256: SHA256
    operation: Literal["BUILD_ONE_SOURCE_WHEEL_OFFLINE"] = "BUILD_ONE_SOURCE_WHEEL_OFFLINE"


class SourceBuildResult(Contract):
    plan_sha256: SHA256
    state: Literal["VERIFIED_ARTIFACT", "FAILED", "UNKNOWN"]
    artifact: WheelArtifact | None = None
    error_code: SafeText | None = None
    original_integrity_verified: bool
    agent_execution_verified: Literal[False] = False

    @model_validator(mode="after")
    def verified(self) -> Self:
        if self.state == "VERIFIED_ARTIFACT" and (
            self.artifact is None or not self.original_integrity_verified or self.error_code
        ):
            raise ValueError("VERIFIED_BUILD_REQUIRES_ARTIFACT_AND_INTEGRITY")
        return self


class InstallationReadiness(Contract):
    state: Literal["READY", "BLOCKED", "UNKNOWN"]
    specification_sha256: SHA256
    verified_wheels: int = Field(ge=0)
    blockers: tuple[SafeText, ...] = ()
    unknowns: tuple[SafeText, ...] = ()
    installed: Literal[False] = False
