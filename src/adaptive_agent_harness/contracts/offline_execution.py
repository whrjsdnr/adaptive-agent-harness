"""Explicit one-attempt authority around a historical read-only installation plan."""

from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .harness import SafeText
from .installation import InstallationMount, OfflineInstallationPlan
from .installation_layout import WheelInstallationLayout
from .installation_review import InstallationBatch


class SecureOfflineInstallationPlan(Contract):
    installation: OfflineInstallationPlan
    cli_validation: bool = Field(default=False, exclude_if=lambda value: not value)
    batches: tuple[InstallationBatch, ...] = Field(default=(), exclude_if=lambda value: not value)
    layouts: tuple[WheelInstallationLayout, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    executor_sha256: SHA256
    operation: Literal["VALIDATE_EPHEMERAL_OFFLINE_INSTALLATION"] = (
        "VALIDATE_EPHEMERAL_OFFLINE_INSTALLATION"
    )
    # Disk is enforced by tmpfs, not a free-space estimate or a writable host bind.
    output_bytes: int = Field(ge=4 * 1024**2, le=4 * 1024**3, multiple_of=4096)
    mounts: tuple[InstallationMount, ...]
    environment: dict[SafeText, SafeText]
    scaffold_policy: Literal["QUARANTINE_UV_VIRTUALENV_HOOK_BEFORE_INTERPRETER_START"] = (
        "QUARANTINE_UV_VIRTUALENV_HOOK_BEFORE_INTERPRETER_START"
    )
    uv_hook_sha256: SHA256
    verify_disk_exhaustion: bool = False
    blockers: tuple[SafeText, ...] = ()
    result_policy: Literal["MANIFEST_ONLY_NO_ENVIRONMENT_PUBLICATION"] = (
        "MANIFEST_ONLY_NO_ENVIRONMENT_PUBLICATION"
    )
    max_attempts: Literal[1] = 1
    automatic_retry: Literal[False] = False
    persistent_activation: Literal[False] = False

    @model_validator(mode="after")
    def bounded(self):
        p = self.installation
        expected_environment = p.environment | {
            "LC_ALL": "C",
            "UV_CONCURRENT_INSTALLS": "1",
            "UV_CONCURRENT_BUILDS": "1",
            "UV_CONCURRENT_DOWNLOADS": "1",
            "RAYON_NUM_THREADS": "1",
        }
        if self.environment != expected_environment:
            raise ValueError("INSTALLATION_ENVIRONMENT_CHANGED")
        if self.output_bytes > min(p.disk_budget_bytes, p.sandbox.ram_bytes // 2):
            raise ValueError("TMPFS_EXCEEDS_APPROVED_DISK_OR_MEMORY_BUDGET")
        if len({m.destination for m in self.mounts}) != len(self.mounts) or any(
            not m.readonly for m in self.mounts
        ):
            raise ValueError("INSTALL_INPUTS_MUST_BE_READONLY")
        return self


class OfflineInstallationApproval(Contract):
    approval_id: UUID = Field(default_factory=uuid4)
    approved_by: SafeText
    decision: Literal["APPROVE", "REJECT"]
    expires_at: AwareDatetime
    plan_sha256: SHA256
    operation: Literal["VALIDATE_EPHEMERAL_OFFLINE_INSTALLATION"] = (
        "VALIDATE_EPHEMERAL_OFFLINE_INSTALLATION"
    )
    persistent_activation: Literal[False] = False


class OfflineInstallationResult(Contract):
    attempt_id: UUID
    approval_id: UUID
    plan_sha256: SHA256
    started_at: datetime
    finished_at: datetime
    state: Literal["VALIDATED_EPHEMERAL", "BLOCKED", "FAILED", "UNKNOWN"]
    error_code: SafeText | None = None
    container_exit_code: int | None = None
    timeout: bool = False
    oom_killed: bool | None = None
    cleanup_verified: bool
    staging_removed: bool
    input_integrity_verified: bool
    report: dict = Field(default_factory=dict)
    environment_published: Literal[False] = False
