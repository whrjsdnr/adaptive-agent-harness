"""Phase17 static composition, separate from runtime approval and device evidence."""

from typing import Literal

from pydantic import Field, JsonValue, model_validator

from .base import SHA256, Contract, Text, content_hash
from .environment import CompatibilityTarget, DependencyResolution
from .hardware_planning import HardwareHarnessPlan, PortingConnectionPlan, StaticAdaptationPlan
from .harness import HostPath
from .requirements import RequirementAnalysis, requirement_analysis_for
from .sensors import DataCompatibilityReport
from .user_incubation import AgentRegistration, HardwareRegistration

Fit = Literal["FIT", "ADAPT_REQUIRED", "INCOMPATIBLE", "UNKNOWN"]
Dimension = Literal[
    "CORE_FIT", "DATA_FIT", "ABI_FIT", "RESOURCE_FIT", "RUNTIME_FIT", "PORTABILITY_FIT"
]


class LocalDependencyInput(Contract):
    path: HostPath
    sha256: SHA256


class EdgePreparationRequest(Contract):
    """All local dependency bytes are caller-pinned; no installer or downloader."""

    context: CompatibilityTarget | None = None
    locks: tuple[LocalDependencyInput, ...] = Field(default=(), max_length=16)
    wheels: tuple[LocalDependencyInput, ...] = Field(default=(), max_length=256)
    os_kernel_required: Text | None = None
    max_live: int = Field(default=20, ge=1, le=20, strict=True)
    benchmark_blocks: int = Field(default=5, ge=5, le=20, strict=True)


class FitAssessment(Contract):
    verdict: Fit
    reasons: tuple[Text, ...] = Field(min_length=1)
    scope: Literal["STATIC_CONTRACT_ONLY"] = "STATIC_CONTRACT_ONLY"
    execution_verified: Literal[False] = False


class EdgeAdaptationPlan(Contract):
    agent: AgentRegistration
    hardware: HardwareRegistration
    requirements: RequirementAnalysis
    requirement_manifest: dict[str, JsonValue]
    hardware_plan: HardwareHarnessPlan
    connections: PortingConnectionPlan
    adaptation: StaticAdaptationPlan
    data: DataCompatibilityReport | None
    dependencies: DependencyResolution | None
    dependency_input_hashes: dict[HostPath, SHA256]
    native_artifacts: dict[str, JsonValue]
    dimensions: dict[Dimension, FitAssessment]
    generation: Literal["BLOCKED", "VM_REQUIRED_PLAN_ONLY", "REVIEW_ONLY", "STATIC_READY"]
    evidence_scope: Literal["RESOURCE_SIMULATION"] = "RESOURCE_SIMULATION"
    benchmark: dict[str, JsonValue]
    porting: dict[str, JsonValue]
    input_sha256: SHA256
    execution_authority: Literal[False] = False
    optimization_verified: Literal[False] = False
    phase6a: Literal["BLOCKED / INCONCLUSIVE"] = "BLOCKED / INCONCLUSIVE"

    @model_validator(mode="after")
    def binding(self):
        if set(self.dimensions) != {
            "CORE_FIT",
            "DATA_FIT",
            "ABI_FIT",
            "RESOURCE_FIT",
            "RUNTIME_FIT",
            "PORTABILITY_FIT",
        }:
            raise ValueError("EDGE_SIX_DIMENSIONS_REQUIRED")
        if self.requirements.agent_source_sha256 != self.agent.analysis.source.content_sha256:
            raise ValueError("EDGE_REQUIREMENT_SOURCE_MISMATCH")
        if (
            content_hash(self.requirements.model_dump(mode="json"))
            != content_hash(requirement_analysis_for(self.agent.analysis).model_dump(mode="json"))
            or self.requirement_manifest.get("source_sha256")
            != self.agent.analysis.source.content_sha256
        ):
            raise ValueError("EDGE_REQUIREMENT_MANIFEST_BINDING")
        plan_hash = content_hash(self.hardware_plan.model_dump(mode="json"))
        if (
            self.connections.harness_plan_sha256 != plan_hash
            or self.adaptation.harness_plan_sha256 != plan_hash
        ):
            raise ValueError("EDGE_PLAN_CHAIN_BINDING")
        if self.hardware_plan.compatibility.agent_profile_sha256 != content_hash(
            self.agent.analysis.model_dump(mode="json")
        ) or self.hardware_plan.compatibility.target_sha256 != content_hash(
            self.hardware.target.model_dump(mode="json")
        ):
            raise ValueError("EDGE_HARDWARE_BINDING_MISMATCH")
        if self.data and self.data.agent_source_sha256 != self.agent.analysis.source.content_sha256:
            raise ValueError("EDGE_DATA_SOURCE_MISMATCH")
        if self.generation in {"STATIC_READY", "REVIEW_ONLY"} and any(
            v.verdict == "INCOMPATIBLE" for v in self.dimensions.values()
        ):
            raise ValueError("EDGE_INCOMPATIBLE_GENERATION_FORBIDDEN")
        if self.generation == "STATIC_READY" and any(
            v.verdict != "FIT" for v in self.dimensions.values()
        ):
            raise ValueError("EDGE_UNKNOWN_IS_NOT_READY")
        return self
