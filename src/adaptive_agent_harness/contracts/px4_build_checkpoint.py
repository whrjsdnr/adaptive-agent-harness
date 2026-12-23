"""Separate installation, image retention and compilation evidence and approvals."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract, content_hash

ImageDigest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


class PX4BuildBindings(Contract):
    run_id: UUID
    base_digest: ImageDigest
    package_lock_sha256: SHA256
    recipe_sha256: SHA256
    probe_sha256: SHA256
    source_manifest_sha256: SHA256
    policy_sha256: SHA256

    def scope_subject(self, scope: Literal["INSTALL", "IMAGE", "COMPILE"]) -> str:
        return content_hash({"scope": scope, "bindings": self.model_dump(mode="json")})


class PX4InstallationEvidence(Contract):
    exit_code: Literal[0]
    packages_verified: Literal[646]
    dpkg_audit_passed: Literal[True]
    apt_check_passed: Literal[True]
    package_lock_sha256: SHA256
    installed_status_sha256: SHA256
    receipt_sha256: SHA256


class PX4InstalledImage(Contract):
    run_id: UUID
    image_id: ImageDigest
    base_digest: ImageDigest
    package_lock_sha256: SHA256
    recipe_sha256: SHA256
    installation_receipt_sha256: SHA256
    installed_status_sha256: SHA256
    rootfs_diff_ids: tuple[ImageDigest, ...] = Field(min_length=1, max_length=128)
    registry_manifest_digest: ImageDigest | None = None
    qualification: Literal["INSTALLATION_ONLY"] = "INSTALLATION_ONLY"
    ABI: Literal["UNKNOWN"] = "UNKNOWN"

    def require_binding(
        self, bindings: PX4BuildBindings, installation: PX4InstallationEvidence
    ) -> None:
        if (
            self.run_id != bindings.run_id
            or self.base_digest != bindings.base_digest
            or self.package_lock_sha256 != bindings.package_lock_sha256
            or self.recipe_sha256 != bindings.recipe_sha256
            or installation.package_lock_sha256 != bindings.package_lock_sha256
            or self.installation_receipt_sha256 != installation.receipt_sha256
            or self.installed_status_sha256 != installation.installed_status_sha256
        ):
            raise ValueError("PX4_INSTALL_IMAGE_BINDING_MISMATCH")


class PX4CompilationEvidence(Contract):
    image_id: ImageDigest
    probe_exit_code: Literal[0]
    configure_exit_code: Literal[0]
    compile_exit_code: Literal[0]
    shared_libraries_resolved: Literal[True]
    elf_machine: Literal[62]
    binary_bytes: int = Field(gt=0, strict=True)
    binary_sha256: SHA256
    receipt_sha256: SHA256


class PX4RetentionBudget(Contract):
    """A new review candidate; never extends a running command or an old grant."""

    total_seconds: Literal[1800] = 1800
    preflight_seconds: int = Field(default=180, gt=0, strict=True)
    install_seconds: int = Field(default=240, gt=0, strict=True)
    image_export_seconds: int = Field(default=360, gt=0, strict=True)
    image_validation_seconds: int = Field(default=60, gt=0, strict=True)
    compile_seconds: int = Field(default=900, gt=0, strict=True)
    evidence_seconds: int = Field(default=55, gt=0, strict=True)
    cleanup_seconds: Literal[5] = 5

    @model_validator(mode="after")
    def finite_partition(self):
        if (
            sum(
                getattr(self, n)
                for n in (
                    "preflight_seconds",
                    "install_seconds",
                    "image_export_seconds",
                    "image_validation_seconds",
                    "compile_seconds",
                    "evidence_seconds",
                    "cleanup_seconds",
                )
            )
            > self.total_seconds
        ):
            raise ValueError("PX4_RETENTION_BUDGET_EXCEEDS_TOTAL")
        return self


class PX4RetentionPolicy(Contract):
    method: Literal["BOUNDED_CONTAINER_COMMIT"] = "BOUNDED_CONTAINER_COMMIT"
    budget: PX4RetentionBudget = Field(default_factory=PX4RetentionBudget)
    cpu_cores: Literal[2] = 2
    ram_bytes: Literal[3221225472] = 3 * 1024**3
    pids: Literal[128] = 128
    network: Literal["none"] = "none"
    retain_stopped_install_on_capture_failure: bool = False
    retained_checkpoint_lifetime_seconds: int = Field(default=86400, gt=0, le=86400, strict=True)
    retries: Literal[0] = 0

    @property
    def sha256(self) -> str:
        return content_hash(self.model_dump(mode="json"))


class PX4StoppedInstallCheckpoint(Contract):
    """An inert installation checkpoint is not a verified image or a retry grant."""

    run_id: UUID
    container_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    container_name: str
    base_digest: ImageDigest
    package_lock_sha256: SHA256
    installed_status_sha256: SHA256
    installation_receipt_sha256: SHA256
    policy_sha256: SHA256
    expires_at: AwareDatetime
    size_rw_bytes: int | None = Field(default=None, ge=0, strict=True)
    size_rootfs_bytes: int | None = Field(default=None, ge=0, strict=True)
    state: Literal["STOPPED_INSTALLATION_ONLY"] = "STOPPED_INSTALLATION_ONLY"
    verified_image: Literal[False] = False
    execution_authority: Literal[False] = False
