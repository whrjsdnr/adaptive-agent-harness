"""Porting declarations and simulated validation, never connection authority."""

import json
import re
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

from pydantic import AfterValidator, Field, JsonValue, StrictBool, model_validator

from .base import SHA256, Contract, EvidenceKind, Fact, Text
from .data import DataReference, DataSchema
from .hardware_planning import PortingConnectionPlan, RequirementReference, TargetReference
from .harness import reject_credentials, reject_sensitive_text
from .profiles import CompatibilityVerdict
from .requirements import RequirementType


def opaque_reference(value: str) -> str:
    reject_sensitive_text(value)
    if not re.fullmatch(r"(?:resource|mock|artifact|target)://[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("OPAQUE_CONNECTION_REFERENCE_REQUIRED")
    return value


ConnectionReference = Annotated[Text, AfterValidator(opaque_reference)]


class ConnectionType(StrEnum):
    DATA_SOURCE = "DATA_SOURCE"
    DATA_SINK = "DATA_SINK"
    API = "API"
    TOOL = "TOOL"
    SERVICE = "SERVICE"
    MODEL_ARTIFACT = "MODEL_ARTIFACT"
    FILESYSTEM = "FILESYSTEM"
    NETWORK = "NETWORK"


class ConnectionCapability(StrEnum):
    READ = "READ"
    WRITE = "WRITE"
    REQUEST = "REQUEST"
    INVOKE = "INVOKE"
    HEALTH = "HEALTH"
    METADATA = "METADATA"
    CONNECT = "CONNECT"


CAPABILITIES = {
    ConnectionType.DATA_SOURCE: {ConnectionCapability.READ},
    ConnectionType.DATA_SINK: {ConnectionCapability.WRITE},
    ConnectionType.API: {ConnectionCapability.REQUEST},
    ConnectionType.TOOL: {ConnectionCapability.INVOKE},
    ConnectionType.SERVICE: {ConnectionCapability.HEALTH},
    ConnectionType.MODEL_ARTIFACT: {ConnectionCapability.METADATA},
    ConnectionType.FILESYSTEM: {ConnectionCapability.READ, ConnectionCapability.WRITE},
    ConnectionType.NETWORK: {ConnectionCapability.CONNECT},
}


class AuthenticationRequirement(Contract):
    required: Fact[StrictBool] = Field(default_factory=Fact)
    method: Fact[Literal["NONE", "REFERENCE"]] = Field(default_factory=Fact)
    credential_reference: DataReference | None = None

    @model_validator(mode="after")
    def coherent(self) -> Self:
        reject_credentials(self.model_dump_json())
        if self.credential_reference is not None and not re.fullmatch(
            r"(?:env|secret)://[A-Za-z0-9_-]{1,128}", self.credential_reference
        ):
            raise ValueError("OPAQUE_AUTHENTICATION_REFERENCE_REQUIRED")
        if self.required.value is False and (
            self.method.value not in (None, "NONE") or self.credential_reference is not None
        ):
            raise ValueError("AUTHENTICATION_REQUIREMENT_MISMATCH")
        if self.required.value is True and self.method.value == "NONE":
            raise ValueError("AUTHENTICATION_REQUIREMENT_MISMATCH")
        if self.credential_reference is not None and (
            self.required.value is not True or self.method.value != "REFERENCE"
        ):
            raise ValueError("AUTHENTICATION_REFERENCE_SCOPE_MISMATCH")
        return self

    @property
    def specified(self) -> bool:
        return (self.required.value is False and self.method.value == "NONE") or (
            self.required.value is True
            and self.method.value == "REFERENCE"
            and self.credential_reference is not None
        )


class ConnectionBinding(Contract):
    """Explicit interface declaration. No approval or credential value field exists."""

    requirement: RequirementReference
    source_reference: Fact[ConnectionReference] = Field(default_factory=Fact)
    required_capabilities: Fact[tuple[ConnectionCapability, ...]] = Field(default_factory=Fact)
    authentication_requirement: AuthenticationRequirement = Field(
        default_factory=AuthenticationRequirement
    )
    data_schema: DataSchema | None = None
    artifact_sha256: Fact[SHA256] = Field(default_factory=Fact)

    @model_validator(mode="after")
    def safe(self) -> Self:
        reject_credentials(self.model_dump_json())
        return self


class ConnectionContract(Contract):
    connection_id: UUID
    requirement_id: UUID
    evidence_id: SHA256
    requirement_type: RequirementType
    requirement_status: Literal["STATIC_OBSERVED", "INFERRED", "DECLARED", "UNKNOWN"]
    connection_type: ConnectionType
    source_reference: Fact[ConnectionReference] = Field(default_factory=Fact)
    target_reference: Fact[ConnectionReference]
    required_capabilities: Fact[tuple[ConnectionCapability, ...]] = Field(default_factory=Fact)
    authentication_requirement: AuthenticationRequirement = Field(
        default_factory=AuthenticationRequirement
    )
    data_schema_reference: Fact[SHA256] = Field(default_factory=Fact)
    artifact_sha256: Fact[SHA256] = Field(default_factory=Fact)
    verification_status: Literal["UNKNOWN", "PLANNED"]
    approval_requirement: Literal["EXPLICIT_REAL_CONNECTION_APPROVAL_REQUIRED"] = (
        "EXPLICIT_REAL_CONNECTION_APPROVAL_REQUIRED"
    )
    access_granted: Literal[False] = False
    execution_authorized: Literal[False] = False

    @property
    def specified(self) -> bool:
        return (
            self.requirement_status != "UNKNOWN"
            and self.source_reference.value is not None
            and self.target_reference.value is not None
            and bool(self.required_capabilities.value)
            and self.authentication_requirement.specified
            and self.data_schema_reference.value is not None
            and (
                self.connection_type != ConnectionType.MODEL_ARTIFACT
                or self.artifact_sha256.value is not None
            )
        )

    @model_validator(mode="after")
    def safe(self) -> Self:
        reject_credentials(self.model_dump_json())
        caps = self.required_capabilities.value
        if caps is not None and (
            not caps
            or len(caps) != len(set(caps))
            or not set(caps) <= CAPABILITIES[self.connection_type]
        ):
            raise ValueError("CONNECTION_CAPABILITY_SCOPE_MISMATCH")
        if self.verification_status != ("PLANNED" if self.specified else "UNKNOWN"):
            raise ValueError("CONNECTION_VERIFICATION_STATUS_MISMATCH")
        return self


class ConnectionSpecificationPlan(Contract):
    agent_profile_sha256: SHA256
    agent_source_sha256: SHA256
    base_plan: PortingConnectionPlan
    bindings: tuple[ConnectionBinding, ...] = Field(default=(), max_length=256)
    connections: tuple[ConnectionContract, ...] = Field(max_length=10000)
    target_evidence: tuple[TargetReference, ...]
    target_compatibility: CompatibilityVerdict
    unmapped_requirements: tuple[RequirementReference, ...] = ()
    environment_verification: Literal["UNKNOWN"] = "UNKNOWN"
    real_connections_verified: Literal[False] = False
    execution_authorized: Literal[False] = False

    @model_validator(mode="after")
    def unique(self) -> Self:
        for ids in (
            [c.connection_id for c in self.connections],
            [c.requirement_id for c in self.connections],
            [b.requirement.requirement_id for b in self.bindings],
        ):
            if len(ids) != len(set(ids)):
                raise ValueError("DUPLICATE_CONNECTION_IDENTITY")
        refs = {
            item.requirement.requirement_id: item.requirement.evidence_id
            for item in self.base_plan.items
        }
        if any(refs.get(c.requirement_id) != c.evidence_id for c in self.connections):
            raise ValueError("CONNECTION_REQUIREMENT_BINDING_MISMATCH")
        return self


class ConnectionEnvironmentComparison(Contract):
    baseline_plan_sha256: SHA256
    target_plan_sha256: SHA256
    changed_target_paths: tuple[Text, ...]
    revalidation_required: Literal[True] = True
    real_connections_verified: Literal[False] = False


class MockValidationPolicy(Contract):
    max_attempts: int = Field(default=1, ge=1, le=3, strict=True)
    max_total_attempts: int = Field(default=128, ge=1, le=1024, strict=True)
    max_connections: int = Field(default=128, ge=1, le=256, strict=True)
    timeout_seconds: float = Field(default=1, gt=0, le=30)
    total_simulated_seconds: float = Field(default=30, gt=0, le=120)


class MockConnectionStep(Contract):
    outcome: Literal["SUCCESS", "FAILURE", "TIMEOUT"] = "SUCCESS"
    simulated_seconds: float = Field(default=0, ge=0, le=60)
    records: tuple[dict[str, JsonValue], ...] = Field(default=(), max_length=64)
    api_status: int | None = Field(default=None, ge=100, le=599, strict=True)
    tool_exit_code: int | None = Field(default=None, ge=-255, le=255, strict=True)
    available: StrictBool | None = None
    artifact_sha256: SHA256 | None = None


class MockConnectionFixture(Contract):
    connection_id: UUID
    connection_sha256: SHA256
    supported_capabilities: tuple[ConnectionCapability, ...] = ()
    authentication_satisfied: Fact[StrictBool] = Field(default_factory=Fact)
    steps: tuple[MockConnectionStep, ...] = Field(min_length=1, max_length=3)
    backend: Literal["IN_MEMORY_MOCK"] = "IN_MEMORY_MOCK"

    @model_validator(mode="after")
    def bounded(self) -> Self:
        try:
            raw = json.dumps(self.model_dump(mode="json"), ensure_ascii=False, allow_nan=False)
        except (ValueError, RecursionError):
            raise ValueError("MOCK_FIXTURE_INVALID_JSON") from None
        if len(raw.encode()) > 64 * 1024:
            raise ValueError("MOCK_FIXTURE_SIZE_LIMIT")
        reject_credentials(raw)
        return self


MockStatus = Literal["MOCK_PASS", "FAIL", "TIMEOUT", "UNKNOWN", "BLOCKED"]


class MockConnectionAttempt(Contract):
    attempt: int = Field(ge=1, le=3, strict=True)
    status: MockStatus
    error_code: Text | None = None
    simulated_seconds: float = Field(ge=0, le=30)

    @model_validator(mode="after")
    def reason(self) -> Self:
        if (self.status == "MOCK_PASS") != (self.error_code is None):
            raise ValueError("MOCK_ATTEMPT_STATUS_MISMATCH")
        return self


class MockConnectionResult(Contract):
    connection_id: UUID
    connection_sha256: SHA256
    status: MockStatus
    error_code: Text | None = None
    attempts: tuple[MockConnectionAttempt, ...] = Field(default=(), max_length=3)
    response_sha256: SHA256 | None = None
    evidence: Literal[EvidenceKind.SIMULATED] = EvidenceKind.SIMULATED
    real_connection_verified: Literal[False] = False

    @model_validator(mode="after")
    def honest(self) -> Self:
        if [a.attempt for a in self.attempts] != list(range(1, len(self.attempts) + 1)):
            raise ValueError("MOCK_ATTEMPT_SEQUENCE")
        if self.status == "MOCK_PASS" and (
            not self.attempts
            or self.attempts[-1].status != "MOCK_PASS"
            or self.error_code is not None
            or self.response_sha256 is None
        ):
            raise ValueError("MOCK_SUCCESS_EVIDENCE_REQUIRED")
        if self.status != "MOCK_PASS" and self.error_code is None:
            raise ValueError("MOCK_FAILURE_REASON_REQUIRED")
        return self


class MockConnectionValidation(Contract):
    validation_id: UUID = Field(default_factory=uuid4)
    connection_plan_sha256: SHA256
    harness_plan_sha256: SHA256
    agent_source_sha256: SHA256
    analysis_sha256: SHA256
    target_sha256: SHA256
    policy: MockValidationPolicy
    status: MockStatus
    results: tuple[MockConnectionResult, ...] = Field(max_length=256)
    unknowns: tuple[Text, ...] = ()
    evidence: Literal[EvidenceKind.SIMULATED] = EvidenceKind.SIMULATED
    real_connections_verified: Literal[False] = False
    execution_authorized: Literal[False] = False

    @model_validator(mode="after")
    def honest(self) -> Self:
        expected = next(
            (
                s
                for s in ("BLOCKED", "FAIL", "TIMEOUT", "UNKNOWN")
                if any(r.status == s for r in self.results)
            ),
            "UNKNOWN" if not self.results or self.unknowns else "MOCK_PASS",
        )
        if self.status != expected:
            raise ValueError("MOCK_AGGREGATE_STATUS_MISMATCH")
        if len({r.connection_id for r in self.results}) != len(self.results):
            raise ValueError("DUPLICATE_MOCK_RESULT")
        if len(self.results) > self.policy.max_connections or any(
            len(r.attempts) > self.policy.max_attempts for r in self.results
        ):
            raise ValueError("MOCK_RESULT_POLICY_LIMIT")
        if any(
            a.simulated_seconds > self.policy.timeout_seconds
            for r in self.results
            for a in r.attempts
        ):
            raise ValueError("MOCK_ATTEMPT_TIMEOUT_LIMIT")
        if sum(len(r.attempts) for r in self.results) > self.policy.max_total_attempts:
            raise ValueError("MOCK_ATTEMPT_BUDGET")
        if sum(
            Decimal(str(a.simulated_seconds)) for r in self.results for a in r.attempts
        ) > Decimal(str(self.policy.total_simulated_seconds)):
            raise ValueError("MOCK_TIME_BUDGET")
        return self
