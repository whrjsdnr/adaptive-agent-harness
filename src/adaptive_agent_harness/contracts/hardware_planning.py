"""Non-executable, source/target-bound hardware and connection review contracts."""

from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import (
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_validator,
)

from .base import SHA256, Contract, Fact, Text, content_hash
from .profiles import CompatibilityCheck, CompatibilityReport, CompatibilityVerdict, ResourceLimits
from .requirements import RequirementType


class RequirementReference(Contract):
    requirement_id: UUID
    evidence_id: SHA256  # Semantic hash of the complete Phase 7A RequirementEvidence row.


class TargetReference(Contract):
    path: Text
    snapshot: JsonValue
    sha256: SHA256

    @model_validator(mode="after")
    def intact(self) -> Self:
        if content_hash(self.snapshot) != self.sha256:
            raise ValueError("TARGET_EVIDENCE_HASH_MISMATCH")
        return self


class OperationalReference(Contract):
    requirement_id: UUID
    evidence_id: SHA256
    field: Text
    fact: JsonValue

    @model_validator(mode="after")
    def intact(self) -> Self:
        if content_hash(self.fact) != self.evidence_id:
            raise ValueError("OPERATIONAL_EVIDENCE_HASH_MISMATCH")
        return self


class EvidenceCompatibilityCheck(Contract):
    check_id: SHA256
    check: CompatibilityCheck
    requirements: tuple[RequirementReference, ...] = ()
    operational_fields: tuple[Text, ...] = ()
    operational_evidence: tuple[OperationalReference, ...] = ()
    target_evidence: tuple[TargetReference, ...] = ()
    unknowns: tuple[Text, ...] = ()
    validation_conditions: tuple[Text, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def intact(self) -> Self:
        if self.check_id != content_hash(self.model_dump(mode="json", exclude={"check_id"})):
            raise ValueError("COMPATIBILITY_CHECK_HASH_MISMATCH")
        if self.check.verdict == CompatibilityVerdict.UNKNOWN and not self.unknowns:
            raise ValueError("UNKNOWN_REASON_REQUIRED")
        return self


class EvidenceCompatibilityReport(Contract):
    agent_profile_sha256: SHA256
    analysis_sha256: SHA256
    target_sha256: SHA256
    report: CompatibilityReport
    checks: tuple[EvidenceCompatibilityCheck, ...] = Field(min_length=1)
    scope: Literal["STATIC_PLANNING_ONLY"] = "STATIC_PLANNING_ONLY"
    execution_verified: Literal[False] = False

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.report.checks != tuple(c.check for c in self.checks):
            raise ValueError("COMPATIBILITY_CHECKS_MISMATCH")
        ids = [c.check_id for c in self.checks]
        if len(set(ids)) != len(ids):
            raise ValueError("DUPLICATE_COMPATIBILITY_CHECK")
        return self


class PlanningField(StrEnum):
    CPU = "resource_limits.cpu_cores"
    MEMORY = "resource_limits.ram_bytes"
    GPU = "gpu_requirement"
    CUDA = "cuda_requirement"
    PYTHON = "python_runtime"
    DEPENDENCIES = "dependencies"
    EXECUTION = "execution_mode"
    CONNECTIONS = "connections"
    SECURITY = "security_policy"


class HarnessPlanningOption(Contract):
    field: PlanningField
    verdict: CompatibilityVerdict
    proposed_value: StrictStr | StrictFloat | StrictInt | StrictBool | None = None
    constraint: Text
    check_ids: tuple[SHA256, ...] = Field(min_length=1)
    reason: Text
    expected_impact: Text
    risks: tuple[Text, ...] = Field(min_length=1)
    validation_conditions: tuple[Text, ...] = Field(min_length=1)
    approval_required: Literal[True] = True


class HardwareHarnessPlan(Contract):
    compatibility: EvidenceCompatibilityReport
    options: tuple[HarnessPlanningOption, ...] = Field(min_length=1, max_length=32)
    resource_limits: ResourceLimits | None = None
    # None means no resource candidate, not unlimited execution.
    resource_ceiling: ResourceLimits | None = None
    python_versions: tuple[Text, ...] = ()
    network: Literal["none"] = "none"
    privileged: Literal[False] = False
    gpu_access_granted: Literal[False] = False
    filesystem_access_granted: Literal[False] = False
    execution_authorized: Literal[False] = False
    performance_improvement: Literal[None] = None

    @model_validator(mode="after")
    def bounded_review(self) -> Self:
        fields = [o.field for o in self.options]
        if len(fields) != len(set(fields)):
            raise ValueError("DUPLICATE_PLANNING_FIELD")
        checks = {c.check_id: c for c in self.compatibility.checks}
        if any(set(o.check_ids) - checks.keys() for o in self.options):
            raise ValueError("UNKNOWN_COMPATIBILITY_CHECK")
        for option in self.options:
            verdict = next(
                v
                for v in (
                    CompatibilityVerdict.UNSUPPORTED,
                    CompatibilityVerdict.UNKNOWN,
                    CompatibilityVerdict.ADAPT_REQUIRED,
                    CompatibilityVerdict.FIT,
                )
                if any(checks[i].check.verdict == v for i in option.check_ids)
            )
            if option.verdict != verdict:
                raise ValueError("PLANNING_VERDICT_MISMATCH")
        if self.resource_limits is not None:
            for field in ("cpu_cores", "ram_bytes"):
                proposed = getattr(self.resource_limits, field)
                ceiling = getattr(self.resource_ceiling, field) if self.resource_ceiling else None
                if proposed is not None and (ceiling is None or proposed > ceiling):
                    raise ValueError("TARGET_RESOURCE_LIMIT")
        return self


class AdaptationReviewStep(Contract):
    option: HarnessPlanningOption
    scope: Literal["HARNESS", "DATA_PIPELINE"]
    disposition: Literal["REVIEW", "NEEDS_INVESTIGATION", "UNSUPPORTED"]


class StaticAdaptationPlan(Contract):
    harness_plan_sha256: SHA256
    steps: tuple[AdaptationReviewStep, ...] = Field(min_length=1)
    order: Literal["HARNESS_AND_PORTING_FIRST"] = "HARNESS_AND_PORTING_FIRST"
    agent_code_change_proposed: Literal[False] = False
    measured_optimization: Literal[False] = False
    execution_authorized: Literal[False] = False


class ConnectionPlanningItem(Contract):
    requirement: RequirementReference
    requirement_type: RequirementType
    verification_status: Literal["STATIC_OBSERVED", "INFERRED", "DECLARED", "UNKNOWN"]
    required: Fact[bool] = Field(default_factory=Fact)
    owner: Literal["PORTING_MANAGER"] = "PORTING_MANAGER"
    disposition: Literal["NEEDS_BINDING", "UNKNOWN"]
    validation_conditions: tuple[Text, ...] = Field(min_length=1)
    approval_required: Literal[True] = True
    access_granted: Literal[False] = False

    @model_validator(mode="after")
    def not_execution_evidence(self) -> Self:
        if self.required.value is not None:
            raise ValueError("STATIC_CONNECTION_NECESSITY_UNKNOWN")
        return self


class PortingConnectionPlan(Contract):
    harness_plan_sha256: SHA256
    analysis_sha256: SHA256
    target_sha256: SHA256
    items: tuple[ConnectionPlanningItem, ...] = Field(max_length=10000)
    connections_implemented: Literal[False] = False
    execution_authorized: Literal[False] = False


class AdaptationBlocker(Contract):
    """Explain a static gate without granting recovery or execution authority."""

    code: Text
    categories: tuple[
        Literal[
            "INTERNAL_DEFECT",
            "EXTERNAL_ARTIFACT_MISSING",
            "CONFIGURATION_MISMATCH",
            "CONTENT_POLICY",
            "NATIVE_ABI",
            "RUNTIME_BINDING",
            "APPROVAL_REQUIRED",
            "HARDWARE_LIMITATION",
            "UNKNOWN",
        ],
        ...,
    ] = Field(min_length=1)
    packages: tuple[Text, ...] = ()
    evidence: tuple[Text, ...] = ()
    recovery: tuple[Text, ...] = Field(min_length=1)
    automation: Literal["AAH_AUTOMATED", "CODEX_ASSISTED", "MANUAL_CONFIGURATION"] = "AAH_AUTOMATED"
    approval_required: StrictBool = False
    reusability: Literal["GENERIC_RULE", "EXACT_ARTIFACT_ENVIRONMENT_ONLY"] = "GENERIC_RULE"


class AgentAdaptationAssessment(Contract):
    agent_source_sha256: SHA256
    target_sha256: SHA256
    environment_sha256: SHA256 | None = None
    scope: Literal["STATIC_REVIEW_NOT_EXECUTION_AUTHORITY"] = (
        "STATIC_REVIEW_NOT_EXECUTION_AUTHORITY"
    )
    automation: Literal["AAH_AUTOMATED"] = "AAH_AUTOMATED"
    backend_calls: tuple[Text, ...]
    compatibility: JsonValue
    dependency_result: JsonValue
    hardware_plan: JsonValue
    native_dependency_result: JsonValue = None
    harness_specification: JsonValue = None
    blockers: tuple[AdaptationBlocker, ...]
    input_evidence_origin: Literal["DECLARED_REPORTS_NOT_RUNTIME_PROOF"] = (
        "DECLARED_REPORTS_NOT_RUNTIME_PROOF"
    )
    execution_readiness: Literal["BLOCKED", "STATIC_REVIEW_REQUIRED"]
    dependency_lock_verified: Literal[False] = False
    runtime_verified: Literal[False] = False
    execution_authority: Literal[False] = False
