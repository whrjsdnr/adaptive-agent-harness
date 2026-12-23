"""Independent environment provisioning; these contracts grant no Agent authority."""

from enum import StrEnum
from pathlib import PurePosixPath
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version
from pydantic import Field, model_validator

from .base import SHA256, Contract, Fact
from .data import DataRequirement
from .harness import BaseImage, HostPath, SafeText, SourcePath
from .optimization import ExperimentBudget
from .profiles import Dependency, EnvironmentVariable, ExecutionMode, ResourceLimits
from .wheel_policy import (
    AcquiredDistributionEvidence,
    CredentialContentApproval,
    CredentialContentReview,
    DistributionSourceApproval,
    PthExceptionApproval,
    PthStartupValidation,
)


class ProvisionOperation(StrEnum):
    CREATE = "CREATE_ENVIRONMENT"
    INSTALL = "INSTALL_WHEELS"
    IMAGE = "BUILD_IMAGE"


class WheelArtifact(Contract):
    name: SafeText
    version: SafeText
    filename: SourcePath
    sha256: SHA256
    size_bytes: int = Field(gt=0, le=4 * 1024**3, strict=True)
    # Informational provenance only; no downloader consumes this URL.
    origin: Literal["LOCK", "LOCAL"] = "LOCK"
    source_url: SafeText | None = None
    metadata_sha256: SHA256 | None = Field(default=None, exclude_if=lambda value: value is None)
    source_approval: DistributionSourceApproval | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    source_evidence: AcquiredDistributionEvidence | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def pinned_wheel(self) -> Self:
        if PurePosixPath(self.filename).name != self.filename:
            raise ValueError("Wheel must have a basename")
        name, version, _, _ = parse_wheel_filename(self.filename)
        if name != canonicalize_name(self.name) or version != Version(self.version):
            raise ValueError("Wheel identity differs from pin")
        if self.source_url is not None:
            from urllib.parse import unquote, urlsplit

            url = urlsplit(self.source_url)
            if (
                url.scheme != "https"
                or url.netloc
                not in ("files.pythonhosted.org", "download.pytorch.org", "download-r2.pytorch.org")
                or not unquote(url.path).endswith("/" + self.filename)
                or ".." in PurePosixPath(unquote(url.path)).parts
                or "\\" in unquote(url.path)
                or (url.netloc != "files.pythonhosted.org" and not url.path.startswith("/whl/"))
                or url.query
                or url.fragment
            ):
                raise ValueError(
                    "Only credential-free pinned official wheel provenance is supported"
                )
            if (
                url.netloc == "download-r2.pytorch.org"
                and self.source_approval is None
                and self.source_evidence is None
            ):
                raise ValueError("EXACT_DISTRIBUTION_SOURCE_APPROVAL_REQUIRED")
        for approval in (self.source_approval, self.source_evidence):
            if approval is None:
                continue
            if (
                self.source_url != approval.url
                or self.filename != approval.filename
                or self.size_bytes != approval.size_bytes
                or self.sha256 != approval.sha256
                or self.metadata_sha256 != approval.metadata_sha256
            ):
                raise ValueError("DISTRIBUTION_SOURCE_APPROVAL_MISMATCH")
            from packaging.tags import parse_tag

            if (
                set().union(*(parse_tag(t) for t in approval.tags))
                != parse_wheel_filename(self.filename)[3]
            ):
                raise ValueError("DISTRIBUTION_SOURCE_TAG_MISMATCH")
        return self


class DependencyResolution(Contract):
    requirements: tuple[Dependency, ...] = ()
    extra_requirements: tuple[SafeText, ...] = ()
    selected_extras: dict[SafeText, tuple[SafeText, ...]] = Field(default_factory=dict)
    wheels: tuple[WheelArtifact, ...] = Field(default=(), max_length=256)
    lock_sha256: tuple[SHA256, ...] = ()
    missing: tuple[SafeText, ...] = ()
    unknowns: tuple[SafeText, ...] = ()

    @model_validator(mode="after")
    def unique(self) -> Self:
        names = [canonicalize_name(w.name) for w in self.wheels]
        if len(names) != len(set(names)):
            raise ValueError("An environment cannot mix versions of one distribution")
        return self


class DistributionMetadata(Contract):
    """Static evidence, never an installed distribution or execution result."""

    name: SafeText
    version: SafeText
    requires_python: SafeText | None = None
    requirements: tuple[SafeText, ...] = ()
    provides_extras: tuple[SafeText, ...] = ()
    sha256: SHA256
    reference: SafeText
    origin: Literal["PROJECT", "WHEEL", "UNBOUND_CACHE", "BOUND_RUNTIME"]
    artifact_binding_sha256: SHA256 | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def runtime_binding_present(self) -> Self:
        if self.origin == "BOUND_RUNTIME" and self.artifact_binding_sha256 is None:
            raise ValueError("RUNTIME_METADATA_BINDING_REQUIRED")
        return self


class DependencyEdge(Contract):
    parent: SafeText
    requirement: SafeText
    active: bool
    evidence: Literal["ROOT", "METADATA", "LOCK_EDGE"]
    reference: SafeText


class DependencyReconciliation(Contract):
    status: Literal["SATISFIABLE", "UNKNOWN", "CONFLICT", "SEARCH_LIMIT"]
    resolution: DependencyResolution | None = None
    selected_versions: dict[SafeText, SafeText] = Field(default_factory=dict)
    alternatives: dict[SafeText, tuple[SafeText, ...]] = Field(default_factory=dict)
    edges: tuple[DependencyEdge, ...] = ()
    reasons: tuple[SafeText, ...] = ()
    search_steps: int = Field(ge=0)
    selection_policy: Literal["FIRST_LOCK_ORDER_WITH_BACKTRACKING"] = (
        "FIRST_LOCK_ORDER_WITH_BACKTRACKING"
    )
    installation_verified: Literal[False] = False


class NativeLibraryRequirement(Contract):
    name: SafeText
    sha256: SHA256 | None = None
    available: Fact[bool] = Field(default_factory=Fact)
    evidence_reference: SafeText


class EnvironmentSpecification(Contract):
    environment_id: UUID = Field(default_factory=uuid4)
    parent_environment_id: UUID | None = None
    agent_id: UUID
    agent_source_sha256: SHA256
    source_root: HostPath
    target_sha256: SHA256
    backend: Literal[ExecutionMode.PYTHON, ExecutionMode.DOCKER]
    python_version: Annotated[str, Field(pattern=r"^3\.12\.[0-9]+$")]
    compatible_tags: tuple[SafeText, ...] = Field(min_length=1, max_length=2000)
    interpreter: HostPath
    interpreter_sha256: SHA256
    installer: HostPath
    installer_sha256: SHA256
    image: BaseImage | None = None
    dependencies: DependencyResolution
    # Models remain separate from executable wheels, and are never deserialized by provisioning.
    model_files: dict[SourcePath, SHA256] = Field(default_factory=dict, max_length=1000)
    model_root: HostPath | None = None
    native_libraries: tuple[NativeLibraryRequirement, ...] = ()
    data_requirement: DataRequirement | None = None
    environment_variables: tuple[EnvironmentVariable, ...] = ()
    tool_requirements: tuple[SafeText, ...] = ()
    resource_limits: ResourceLimits
    runtime_network: Literal["none"] = "none"
    privileged: Literal[False] = False
    source_mutation: Literal[False] = False
    external_llm: Literal[False] = False
    max_wheel_bytes: int = Field(default=4 * 1024**3, gt=0, le=4 * 1024**3)
    max_total_wheel_bytes: int = Field(default=16 * 1024**3, gt=0, le=32 * 1024**3)
    pth_exceptions: tuple[PthExceptionApproval, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    pth_startup_validations: tuple[PthStartupValidation, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    credential_reviews: tuple[CredentialContentReview, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    credential_approvals: tuple[CredentialContentApproval, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def explicit_environment(self) -> Self:
        if self.model_files and self.model_root is None:
            raise ValueError("Model manifest requires an explicit read-only source root")
        if (self.backend == ExecutionMode.DOCKER) != (self.image is not None):
            raise ValueError("Only Docker environments require a base image")
        if self.image and "@sha256:" not in self.image.reference:
            raise ValueError("Environment images must be digest pinned")
        if self.resource_limits.cpu_cores is None or self.resource_limits.ram_bytes is None:
            raise ValueError("CPU and RAM budgets must be explicit")
        if any(
            "site-packages" in p or p in (".venv", "venv")
            for p in PurePosixPath(self.interpreter).parts
        ):
            raise ValueError("Use a pinned base interpreter, not an existing virtual environment")
        if self.parent_environment_id == self.environment_id:
            raise ValueError("An environment cannot be its own parent")
        return self


class ProvisionApproval(Contract):
    approval_id: UUID = Field(default_factory=uuid4)
    approved_by: SafeText
    specification_sha256: SHA256
    operations: tuple[ProvisionOperation, ...] = Field(min_length=1)
    budget: ExperimentBudget
    # Current builder is deliberately offline; retrieval needs a future separate adapter/approval.
    allow_network: Literal[False] = False

    @model_validator(mode="after")
    def bounded(self) -> Self:
        if self.budget.max_runs > 100 or self.budget.max_total_seconds > 3600:
            raise ValueError("Provisioning approval exceeds bounded trial budget")
        return self


class ProvisionResult(Contract):
    attempt_id: UUID
    environment_id: UUID
    approval_id: UUID
    specification_sha256: SHA256
    state: Literal[
        "CREATED_EMPTY",
        "INSTALLED_UNVALIDATED",
        "IMAGE_BUILT_UNVALIDATED",
        "NEEDS_DEPENDENCY",
        "FAILED",
        "UNKNOWN",
    ]
    environment_path: HostPath | None = None
    image_id: SafeText | None = None
    error_code: SafeText | None = None
    original_environment_modified: Literal[False] = False
    agent_execution_verified: Literal[False] = False


class EnvironmentFailureKind(StrEnum):
    DEPENDENCY = "DEPENDENCY_FAILURE"
    RUNTIME = "RUNTIME_FAILURE"
    FILESYSTEM = "FILESYSTEM_PERMISSION_FAILURE"
    ABI = "NATIVE_LIBRARY_ABI_FAILURE"
    RESOURCE = "RESOURCE_LIMIT_FAILURE"
    INTEGRATION = "DATA_TOOL_INTEGRATION_FAILURE"
    FUNCTIONAL = "AGENT_FUNCTIONAL_FAILURE"
    UNKNOWN = "UNKNOWN"


class EnvironmentFailure(Contract):
    run_id: UUID
    kind: EnvironmentFailureKind
    error_code: SafeText
    evidence_references: tuple[SafeText, ...] = Field(min_length=1)


class EnvironmentRepair(Contract):
    failure: EnvironmentFailure
    field: Literal[
        "dependencies",
        "private_cache",
        "private_shm",
        "resource_limits",
        "runtime_configuration",
        "data_binding",
        "investigation",
    ]
    reason: SafeText
    validation_required: tuple[SafeText, ...] = Field(min_length=1)
    apply_automatically: Literal[False] = False


class ValidationStage(StrEnum):
    IMPORTS = "IMPORTS"
    MODELS = "MODEL_LOADING"
    INFERENCE = "INFERENCE"
    SCRIPTED = "SCRIPTED_LLM"
    RUNTIME = "HEADLESS_RUNTIME"
    POLICY = "FUNCTIONAL_POLICY"
    EQUIVALENCE = "NATIVE_CONTAINER_EQUIVALENCE"
    BASELINE = "BASELINE"
    CANDIDATES = "CANDIDATES"


class CompatibilityTarget(Contract):
    """A static marker/tag context, not an executable provisioning specification."""

    python_version: Annotated[str, Field(pattern=r"^3\.[0-9]+\.[0-9]+$")]
    sys_platform: Literal["linux", "win32", "darwin"] = "linux"
    architecture: Literal["x86_64", "aarch64", "arm64", "AMD64"] = "x86_64"
    compatible_tags: tuple[SafeText, ...] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def matching_tags(self) -> Self:
        from packaging.tags import parse_tag

        minor = "".join(self.python_version.split(".")[:2])
        for value in self.compatible_tags:
            for tag in parse_tag(value):
                older = (
                    tag.interpreter.startswith(("cp3", "py3"))
                    and tag.interpreter[2:].isdigit()
                    and int(tag.interpreter[2:]) <= int(minor)
                )
                if tag.interpreter not in ("cp" + minor, "py" + minor, "py3") and not (
                    older and (tag.interpreter.startswith("py") or tag.abi == "abi3")
                ):
                    raise ValueError("Tag interpreter differs from static Python target")
                if tag.platform != "any":
                    platform = tag.platform
                    if self.sys_platform == "linux" and not platform.startswith(
                        ("manylinux", "musllinux", "linux")
                    ):
                        raise ValueError("Tag OS differs from static target")
                    if self.sys_platform == "darwin" and not platform.startswith("macosx"):
                        raise ValueError("Tag OS differs from static target")
                    if self.sys_platform == "win32" and not platform.startswith("win"):
                        raise ValueError("Tag OS differs from static target")
                    architecture = (
                        "amd64"
                        if self.architecture in ("x86_64", "AMD64") and self.sys_platform == "win32"
                        else self.architecture
                    )
                    if not platform.endswith(architecture):
                        raise ValueError("Tag architecture differs from static target")
        return self


class CompatibilityUnit(Contract):
    name: SafeText
    target: CompatibilityTarget
    requirements: tuple[SafeText, ...] = Field(default=(), max_length=256)
    # False requires evidence that the worker does not import the Agent package.
    imports_agent: bool = True


class SplitEnvironmentBoundary(Contract):
    transport: Literal["PRIVATE_JSON_FILES", "LOCAL_IPC"]
    request_schema: SafeText
    response_schema: SafeText
    max_request_bytes: int = Field(gt=0, le=1024**2)
    max_response_bytes: int = Field(gt=0, le=1024**2)
    timeout_seconds: int = Field(gt=0, le=3600)
    evidence_references: tuple[SafeText, ...] = Field(min_length=1)
    security_requirements: tuple[SafeText, ...] = Field(min_length=1)
    # Static inspection cannot supply a measured IPC latency.
    measured_latency_ms: Literal[None] = None


class EnvironmentSearchOption(Contract):
    candidate_id: SafeText
    strategy: Literal["PACKAGE_VERSIONS", "PYTHON_RUNTIME", "OPTIONAL_BACKEND", "SPLIT"]
    agent_source_sha256: SHA256
    units: tuple[CompatibilityUnit, ...] = Field(min_length=1, max_length=4)
    preserves_required_features: Literal["YES", "NO", "UNKNOWN"] = "UNKNOWN"
    interface_evidence: tuple[SafeText, ...] = ()
    split_boundary: SplitEnvironmentBoundary | None = None
    agent_modification_required: bool = False

    @model_validator(mode="after")
    def distinct_units(self) -> Self:
        if len({u.name for u in self.units}) != len(self.units):
            raise ValueError("Duplicate environment unit")
        if (len(self.units) > 1) != (self.strategy == "SPLIT"):
            raise ValueError("Only SPLIT candidates may have multiple units")
        return self


class CompatibilityUnitResult(Contract):
    unit: CompatibilityUnit
    reconciliation: DependencyReconciliation
    dependency_diff: dict[SafeText, tuple[SafeText | None, SafeText | None]]
    # All are required acquisitions, not permission to fetch them.
    required_wheels: tuple[WheelArtifact, ...] = ()
    new_downloads: tuple[WheelArtifact, ...] = ()
    wheel_builds: tuple[SafeText, ...] = ()
    unknowns: tuple[SafeText, ...] = ()


class EnvironmentCandidate(Contract):
    option: EnvironmentSearchOption
    status: Literal["STATIC_COMPATIBLE", "NEEDS_EVIDENCE", "CONFLICT", "BLOCKED"]
    units: tuple[CompatibilityUnitResult, ...]
    python_changes: tuple[SafeText, ...]
    evidence_references: tuple[SafeText, ...]
    reasons: tuple[SafeText, ...]
    risks: tuple[SafeText, ...]
    # Null means unmeasured; wheel bytes are declared archive sizes, not RAM estimates.
    declared_wheel_bytes: int = Field(ge=0)
    estimated_peak_ram_bytes: int | None = Field(default=None, gt=0)
    estimated_disk_bytes: int | None = Field(default=None, gt=0)
    estimated_validation_seconds: float | None = Field(default=None, gt=0)
    execution_verified: Literal[False] = False


class EnvironmentResolutionPlan(Contract):
    agent_source_sha256: SHA256
    lock_sha256: tuple[SHA256, ...]
    metadata_sha256: dict[SafeText, SHA256]
    status: Literal["PLAN_AVAILABLE", "BLOCKED"]
    candidates: tuple[EnvironmentCandidate, ...] = Field(max_length=32)
    recommended_candidate_id: SafeText | None = None
    installation_steps: tuple[SafeText, ...]
    validation_steps: tuple[SafeText, ...]
    rollback_steps: tuple[SafeText, ...]
    approval_required: tuple[SafeText, ...]
    apply_automatically: Literal[False] = False

    @model_validator(mode="after")
    def reviewed_recommendation(self) -> Self:
        if any(c.option.agent_source_sha256 != self.agent_source_sha256 for c in self.candidates):
            raise ValueError("Candidate source differs from resolution plan")
        eligible = {
            c.option.candidate_id for c in self.candidates if c.status == "STATIC_COMPATIBLE"
        }
        if self.status == "BLOCKED":
            if self.recommended_candidate_id is not None:
                raise ValueError("Blocked plans cannot recommend an environment")
        elif self.recommended_candidate_id not in eligible:
            raise ValueError("Plan recommendation requires a static-compatible candidate")
        return self
