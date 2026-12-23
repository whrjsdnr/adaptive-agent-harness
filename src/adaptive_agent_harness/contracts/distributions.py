"""Per-Wheel hardware evidence and plan-only target-aware distribution selection."""

from typing import Literal, Self

from packaging.utils import canonicalize_name
from packaging.version import Version
from pydantic import Field, model_validator

from .base import SHA256, Contract, EvidenceKind, Fact, PositiveInteger
from .environment import (
    DependencyReconciliation,
    DistributionMetadata,
    NativeLibraryRequirement,
    WheelArtifact,
)
from .harness import SafeText
from .profiles import CompatibilityReport


class DistributionVariant(Contract):
    variant_id: SafeText
    # Distribution identity, not an import-module alias or a replacement approval.
    requirement_name: SafeText
    wheel: WheelArtifact
    metadata: DistributionMetadata | None = None
    metadata_for_wheel_sha256: SHA256 | None = None
    compute: Fact[Literal["CPU_ONLY", "CUDA_ENABLED", "CUDA_REQUIRED"]] = Field(
        default_factory=Fact
    )
    evidence_references: tuple[SafeText, ...] = ()
    native_libraries: tuple[NativeLibraryRequirement, ...] = ()
    installed_size_bytes: Fact[PositiveInteger] = Field(default_factory=Fact)
    min_ram_bytes: Fact[PositiveInteger] = Field(default_factory=Fact)

    @model_validator(mode="after")
    def bound_identity(self) -> Self:
        if canonicalize_name(self.requirement_name) != canonicalize_name(self.wheel.name):
            raise ValueError(
                "A different distribution cannot satisfy a requirement by import alias"
            )
        if self.metadata is not None:
            if (canonicalize_name(self.metadata.name), Version(self.metadata.version)) != (
                canonicalize_name(self.wheel.name),
                Version(self.wheel.version),
            ):
                raise ValueError("Wheel/METADATA identity mismatch")
            if self.wheel.metadata_sha256 and self.wheel.metadata_sha256 != self.metadata.sha256:
                raise ValueError("Wheel/METADATA hash mismatch")
        if self.metadata_for_wheel_sha256 is not None:
            if self.metadata is None or self.metadata_for_wheel_sha256 != self.wheel.sha256:
                raise ValueError("METADATA binding differs from the reviewed Wheel")
            if self.metadata.origin != "WHEEL":
                raise ValueError("Cache metadata cannot establish original Wheel binding")
        if self.compute.value is not None and not self.evidence_references:
            raise ValueError("Compute classification requires explicit evidence")
        if (
            self.installed_size_bytes.value is not None
            and self.installed_size_bytes.evidence != EvidenceKind.MEASURED
        ):
            raise ValueError(
                "Installed size requires a measurement; archive size is not installed size"
            )
        return self


class PackageHardwareEvidence(Contract):
    name: SafeText
    metadata_sha256: SHA256
    category: Literal["GPU_LIBRARIES", "GPU_COMPILER"]
    reference: SafeText


class HardwareEnvironmentOption(Contract):
    candidate_id: SafeText
    scope: Literal["GENERAL", "CPU_ONLY"]
    variant_ids: tuple[SafeText, ...] = Field(default=(), max_length=64)
    # Full-environment observations, never sums of per-library resident set sizes.
    installed_size_bytes: Fact[PositiveInteger] = Field(default_factory=Fact)
    min_ram_bytes: Fact[PositiveInteger] = Field(default_factory=Fact)

    @model_validator(mode="after")
    def measured_disk(self) -> Self:
        if (
            self.installed_size_bytes.value is not None
            and self.installed_size_bytes.evidence != EvidenceKind.MEASURED
        ):
            raise ValueError("Installed size requires a measurement")
        return self


class HardwareCandidateResult(Contract):
    candidate_id: SafeText
    scope: Literal["GENERAL", "CPU_ONLY"]
    status: Literal["STATIC_FIT", "UNKNOWN", "CONFLICT", "UNSUPPORTED"]
    reconciliation: DependencyReconciliation
    selected_variants: tuple[SafeText, ...]
    selected_distributions: tuple[DistributionVariant, ...]
    derived_lock_sha256: tuple[SHA256, ...]
    metadata_sha256: dict[SafeText, SHA256]
    selected_wheels: tuple[WheelArtifact, ...]
    source_wheels_needed: tuple[SafeText, ...]
    dependency_diff: dict[SafeText, tuple[SafeText | None, SafeText | None]]
    gpu_dependencies: tuple[SafeText, ...]
    reasons: tuple[SafeText, ...]
    evidence_references: tuple[SafeText, ...]
    # These totals are null if an archive inventory is incomplete.
    declared_archive_bytes: int | None = Field(default=None, ge=0)
    new_download_bytes: int | None = Field(default=None, ge=0)
    known_registry_archive_bytes: int | None = Field(default=None, ge=0)
    known_registry_download_bytes: int | None = Field(default=None, ge=0)
    installed_size_bytes: Fact[PositiveInteger] = Field(default_factory=Fact)
    min_ram_bytes: Fact[PositiveInteger] = Field(default_factory=Fact)
    execution_verified: Literal[False] = False


class HardwareResolutionPlan(Contract):
    agent_source_sha256: SHA256
    target_sha256: SHA256
    input_lock_sha256: tuple[SHA256, ...]
    target_compatibility: CompatibilityReport
    candidates: tuple[HardwareCandidateResult, ...]
    recommended_candidate_id: SafeText | None
    gpu_requirement: Fact[bool]
    cuda_requirement: Fact[bool]
    gpu_present: Fact[bool]
    cuda_supported: Fact[bool]
    approval_required: tuple[SafeText, ...]
    rollback: tuple[SafeText, ...]
    apply_automatically: Literal[False] = False
