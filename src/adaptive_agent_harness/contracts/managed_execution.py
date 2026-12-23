"""Exact, expiring local-trial authority. These contracts do not grant approval themselves."""

from datetime import UTC, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, model_validator

from .base import SHA256, Contract, content_hash
from .profiles import ResourceLimits
from .runtime import BaselineResult, ExecutionApproval


class ManagedExecutionApproval(Contract):
    execution: ExecutionApproval
    run_id: UUID
    plan_sha256: SHA256
    implementation_sha256: SHA256
    docker_sha256: SHA256
    base_image_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$", strict=True)
    expires_at: AwareDatetime
    allow_shared_user_namespace: StrictBool = False
    resource_budget: ResourceLimits | None = Field(default=None, exclude_if=lambda v: v is None)
    pids_budget: int = Field(default=16, ge=1, le=256, strict=True, exclude_if=lambda v: v == 16)
    max_run_seconds: float = Field(default=60, gt=0, le=86400, exclude_if=lambda v: v == 60)
    max_build_seconds: float = Field(default=60, gt=0, le=3600, exclude_if=lambda v: v == 60)
    allow_prepared_data: StrictBool = Field(default=False, exclude_if=lambda v: not v)
    allow_preinstalled: StrictBool = Field(default=False, exclude_if=lambda v: not v)
    allow_support_files: StrictBool = Field(default=False, exclude_if=lambda v: not v)
    scope: Literal["SINGLE_DEPENDENCY_FREE_LOCAL_TRIAL", "SINGLE_APPROVED_CONTAINER_TRIAL"] = (
        "SINGLE_DEPENDENCY_FREE_LOCAL_TRIAL"
    )

    @model_validator(mode="after")
    def offline_only(self) -> Self:
        if self.execution.allow_runtime_network or self.execution.allow_build_network:
            raise ValueError("MANAGED_NETWORK_FORBIDDEN")
        if self.expires_at <= self.created_at:
            raise ValueError("APPROVAL_TIME_REVERSED")
        if self.scope == "SINGLE_DEPENDENCY_FREE_LOCAL_TRIAL" and (
            self.resource_budget is not None
            or self.pids_budget != 16
            or self.max_run_seconds != 60
            or self.max_build_seconds != 60
            or self.allow_prepared_data
            or self.allow_preinstalled
            or self.allow_support_files
        ):
            raise ValueError("LEGACY_TRIAL_SCOPE_CANNOT_EXPAND")
        if self.resource_budget is not None and (
            self.resource_budget.cpu_cores is None or self.resource_budget.ram_bytes is None
        ):
            raise ValueError("EXPLICIT_MANAGED_RESOURCE_BUDGET_REQUIRED")
        return self

    def require_current(self) -> None:
        if datetime.now(UTC) >= self.expires_at:
            raise ValueError("EXECUTION_APPROVAL_EXPIRED")


class ManagedExecutionReceipt(Contract):
    run_id: UUID
    harness_id: UUID
    approval_sha256: SHA256
    approval: ManagedExecutionApproval
    result_sha256: SHA256
    result: BaselineResult
    audit: tuple[Literal["RESERVED", "START_CONFIRMED", "RESULT_STORED"], ...]
    evidence_scope: Literal["DOCKER_LOCAL_TRIAL"] = "DOCKER_LOCAL_TRIAL"

    # A checksum detects accidental/tampered content against a separately held digest,
    # not an authenticated signature or an externally anchored audit chain.
    @model_validator(mode="after")
    def bound(self) -> Self:
        if (
            self.result.runtime.run_id != self.run_id
            or self.approval.run_id != self.run_id
            or self.result.approval != self.approval.execution
            or content_hash(self.approval.model_dump(mode="json")) != self.approval_sha256
            or self.result.benchmark.harness_id != self.harness_id
            or content_hash(self.result.model_dump(mode="json")) != self.result_sha256
            or self.audit
            not in (
                ("RESERVED", "RESULT_STORED"),
                ("RESERVED", "START_CONFIRMED", "RESULT_STORED"),
            )
            or ("START_CONFIRMED" in self.audit) != self.result.runtime.execution_started
        ):
            raise ValueError("MANAGED_RECEIPT_BINDING_MISMATCH")
        return self
