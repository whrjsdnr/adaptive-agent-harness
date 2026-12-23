"""Personal build-session authority; never Managed or physical-hardware permission."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .buildkit_watchdog import DevTestBuildKitWatchdogPolicy, DockerLoadMemoryPolicy
from .llm import SessionAudit


class DevBuildSessionScope(Contract):
    mode: Literal["DEV_TEST"] = "DEV_TEST"
    session_id: UUID = Field(default_factory=uuid4)
    project_root: str
    test_root: str
    context_root: str
    payload_sha256: SHA256  # Context inventory excluding the editable COPY-only recipe.
    objective: Literal["VERIFY_PX4_RUNTIME_COPY_ONLY_IMAGE"] = "VERIFY_PX4_RUNTIME_COPY_ONLY_IMAGE"
    command_family: Literal["LOCAL_COPY_ONLY_BUILDKIT"] = "LOCAL_COPY_ONLY_BUILDKIT"
    base_image_id: SHA256
    bundle_manifest_sha256: SHA256
    docker_sha256: SHA256
    buildx_path: str | None = Field(default=None, exclude_if=lambda v: v is None)
    buildx_sha256: SHA256 | None = Field(default=None, exclude_if=lambda v: v is None)
    base_oci_root: str | None = Field(default=None, exclude_if=lambda v: v is None)
    expires_at: AwareDatetime
    max_builds: int = Field(default=5, ge=1, le=5)
    session_seconds: int = Field(default=3600, ge=1, le=3600)
    watchdog: DevTestBuildKitWatchdogPolicy = Field(default_factory=DevTestBuildKitWatchdogPolicy)
    external_network: Literal[False] = False
    container_runs: Literal[0] = 0
    hardware_control: Literal[False] = False
    api_requests: Literal[0] = 0
    cost_budget_usd: Literal[0] = 0
    foreign_resource_changes: Literal[False] = False
    cleanup: Literal["OWNED_ONLY_CONFIRMED_BEFORE_RETRY"] = "OWNED_ONLY_CONFIRMED_BEFORE_RETRY"

    @model_validator(mode="after")
    def bounded_expiry(self):
        if not 0 < (self.expires_at - self.created_at).total_seconds() <= 86400:
            raise ValueError("DEV_BUILD_SESSION_EXPIRY_INVALID")
        pins = (self.buildx_path, self.buildx_sha256, self.base_oci_root)
        if any(v is not None for v in pins) and not all(v is not None for v in pins):
            raise ValueError("DEV_BUILD_SESSION_CLIENT_PINS_INCOMPLETE")
        return self


class DevBuildCompletion(Contract):
    status: Literal["SUCCESS", "FAILED"]
    failure_code: str | None = Field(default=None, max_length=128)
    error_fingerprint: SHA256 | None = None
    receipt_sha256: SHA256
    terminated: bool
    cleanup_verified: bool
    evidence_preserved: bool
    safety_verified: bool
    integrity_verified: bool
    ownership_verified: bool
    external_work: bool = False

    @model_validator(mode="after")
    def failure_evidence(self):
        if self.status == "FAILED" and (not self.failure_code or not self.error_fingerprint):
            raise ValueError("DEV_BUILD_FAILURE_EVIDENCE_REQUIRED")
        if self.status == "SUCCESS" and (self.failure_code or self.error_fingerprint):
            raise ValueError("DEV_BUILD_SUCCESS_HAS_FAILURE")
        return self


class DevBuildAttempt(Contract):
    run_id: UUID
    subject_sha256: SHA256
    implementation_sha256: SHA256
    input_sha256: SHA256
    output_root: str
    deadline_monotonic: float = Field(ge=0)
    approval_id: UUID
    completion: DevBuildCompletion | None = None


class DevBuildSessionLedger(Contract):
    payload_kind: Literal["DEV_BUILD_SESSION_V1"] = "DEV_BUILD_SESSION_V1"
    scope_sha256: SHA256
    session_approval_id: UUID
    opened_at: AwareDatetime
    opened_monotonic: float = Field(ge=0)
    boot_id: UUID
    attempts: tuple[DevBuildAttempt, ...] = Field(default=(), max_length=5)
    halted: str | None = None
    reports: SessionAudit = Field(default_factory=SessionAudit)


class BridgeGoalSessionScope(Contract):
    """A proposed exact goal delegation, never authority by construction."""

    mode: Literal["PERSONAL_DEV_TEST"] = "PERSONAL_DEV_TEST"
    objective: Literal["BRIDGE_CONFIG_AND_ABI"] = "BRIDGE_CONFIG_AND_ABI"
    session_id: UUID = Field(default_factory=uuid4)
    project_root: str
    output_root: str
    source_image_id: str
    base_image_id: str
    lock_sha256: SHA256
    expires_at: AwareDatetime
    session_seconds: Literal[5400] = 5400
    max_image_attempts: int = Field(default=5, ge=1, le=5)
    max_ABI_probes: int = Field(default=5, ge=1, le=5)
    max_exports: int = Field(default=5, ge=0, le=5)
    input_archive_proof: str | None = Field(default=None, exclude_if=lambda v: v is None)
    input_load_artifact_proof: str | None = Field(default=None, exclude_if=lambda v: v is None)
    load_memory_policy: DockerLoadMemoryPolicy | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    cpu_cores: Literal[2] = 2
    ram_bytes: Literal[3221225472] = 3221225472
    swap_bytes: Literal[0] = 0
    pids: Literal[128] = 128
    network: Literal["none"] = "none"
    concurrency: Literal[1] = 1
    external_downloads: Literal[0] = 0
    paid_api_cost: Literal[0] = 0
    installations: Literal[0] = 0
    hardware_control: Literal[False] = False
    immutable_files: dict[str, SHA256]
    mutable_files: tuple[str, ...]
    parent_records: dict[str, SHA256]

    @model_validator(mode="after")
    def bounded_goal(self):
        import re
        from pathlib import Path

        project, output = Path(self.project_root), Path(self.output_root)
        if (
            not project.is_absolute()
            or not output.is_absolute()
            or not output.is_relative_to(project / "artifacts")
        ):
            raise ValueError("BRIDGE_GOAL_PATH_SCOPE")
        if (
            ".." in project.parts
            or ".." in output.parts
            or not 0 < (self.expires_at - self.created_at).total_seconds() <= 86400
        ):
            raise ValueError("BRIDGE_GOAL_EXPIRY_OR_PATH")
        if any(
            re.fullmatch(r"sha256:[a-f0-9]{64}", v) is None
            for v in (self.source_image_id, self.base_image_id)
        ):
            raise ValueError("BRIDGE_GOAL_IMAGE_ID")
        for name in (*self.immutable_files, *self.mutable_files, *self.parent_records):
            path = Path(name)
            if not path.is_absolute() or ".." in path.parts or not path.is_relative_to(project):
                raise ValueError("BRIDGE_GOAL_FILE_SCOPE")
        if set(self.mutable_files) & (set(self.immutable_files) | set(self.parent_records)):
            raise ValueError("BRIDGE_GOAL_MUTABLE_PROTECTED_OVERLAP")
        if self.input_archive_proof is not None:
            proof = Path(self.input_archive_proof)
            if (
                self.max_exports != 0
                or str(proof) not in self.immutable_files
                or not proof.is_relative_to(project / "artifacts")
            ):
                raise ValueError("BRIDGE_GOAL_ARCHIVE_PROOF_PIN_REQUIRED")
        if self.input_load_artifact_proof is not None:
            proof = Path(self.input_load_artifact_proof)
            if (
                self.max_exports != 0
                or self.input_archive_proof is None
                or str(proof) not in self.immutable_files
                or not proof.is_relative_to(project / "artifacts")
            ):
                raise ValueError("BRIDGE_GOAL_LOAD_ARTIFACT_PIN_REQUIRED")
        if self.load_memory_policy is not None and self.input_load_artifact_proof is None:
            raise ValueError("BRIDGE_GOAL_LOAD_POLICY_REQUIRES_VERIFIED_ARTIFACT")
        return self
