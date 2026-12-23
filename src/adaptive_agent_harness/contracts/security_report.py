"""Privacy-minimal, advisory SOC reporting. No execution or policy authority."""

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, field_validator, model_validator

from .base import SHA256, Contract, EvidenceKind

MAX_REPORT_BYTES = 65536
ReportEvidence = Literal[EvidenceKind.SIMULATED, EvidenceKind.MEASURED, EvidenceKind.UNVERIFIED]
ReferenceIDs = Annotated[tuple[UUID, ...], Field(max_length=64)]


class SecurityRisk(StrEnum):
    UNKNOWN = "UNKNOWN"
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class AgentHealth(StrEnum):
    UNKNOWN = "UNKNOWN"
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    STOPPED = "STOPPED"


class SOCBinding(Contract):
    """Trusted composition identity, never an approval or transport authentication."""

    agent_id: UUID
    harness_id: UUID
    run_id: UUID
    request_id: UUID
    agent_source_sha256: SHA256
    soc_revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$", strict=True)]
    execution_evidence: ReportEvidence = EvidenceKind.UNVERIFIED


class ReportEvidenceReference(Contract):
    reference_id: UUID
    agent_id: UUID
    run_id: UUID
    source_record_id: UUID
    source_sha256: SHA256
    kind: Literal["EVENT", "ASSESSMENT", "READ_ONLY_TOOL", "MODEL_RESULT", "POLICY", "AUDIT"]
    evidence: ReportEvidence
    # The digest identifies an upstream record; it does not prove its truth or audit integrity.


class DetectedSecurityEvent(Contract):
    event_id: UUID
    incident_id: UUID
    category: Literal["AUTHENTICATION", "NETWORK", "DNS", "RESOURCE", "UNKNOWN"] = "UNKNOWN"
    severity: SecurityRisk = SecurityRisk.UNKNOWN
    evidence_references: ReferenceIDs = ()

    @model_validator(mode="after")
    def requires_evidence(self) -> Self:
        if not self.evidence_references:
            raise ValueError("EVENT_EVIDENCE_REQUIRED")
        return self


class AssessmentSummary(Contract):
    """Structured summary only: no raw LLM prose, incident context or identifiers in text."""

    status: Literal["REPORTED", "UNAVAILABLE", "UNKNOWN"] = "UNKNOWN"
    assessment_id: UUID | None = None
    risk: SecurityRisk = SecurityRisk.UNKNOWN
    evidence_references: ReferenceIDs = ()

    @model_validator(mode="after")
    def supported_assessment(self) -> Self:
        if self.status == "REPORTED":
            if self.assessment_id is None or not self.evidence_references:
                raise ValueError("ASSESSMENT_EVIDENCE_REQUIRED")
        elif self.assessment_id is not None or self.evidence_references or self.risk != "UNKNOWN":
            raise ValueError("UNOBSERVED_ASSESSMENT_MUST_REMAIN_UNKNOWN")
        return self


class ReportPolicyStatus(Contract):
    # Exact PolicyDecision serialized values from SOC; scoped to the observed READ operation.
    decision: Literal["allow", "require_approval", "deny", "UNKNOWN"] = "UNKNOWN"
    scope: Literal["READ_ONLY"] = "READ_ONLY"
    write_status: Literal["WRITE_DENIED", "UNKNOWN"] = "UNKNOWN"
    restricted_response: Literal["UNKNOWN", "NOT_REPORTED"] = "UNKNOWN"
    evidence_references: ReferenceIDs = ()
    audit_references: ReferenceIDs = ()
    audit_integrity: Literal["NOT_VERIFIED"] = "NOT_VERIFIED"

    @model_validator(mode="after")
    def policy_evidence(self) -> Self:
        if (self.decision != "UNKNOWN" or self.write_status == "WRITE_DENIED") and not (
            self.evidence_references
        ):
            raise ValueError("POLICY_EVIDENCE_REQUIRED")
        return self


class ReadOnlyInvestigationResult(Contract):
    incident_id: UUID
    result_id: UUID
    permission: Literal["system_read", "network_read", "file_read"]
    status: Literal["REPORTED", "FAILED", "UNKNOWN"] = "UNKNOWN"
    evidence_references: ReferenceIDs = ()

    @model_validator(mode="after")
    def read_evidence(self) -> Self:
        if self.status == "REPORTED" and not self.evidence_references:
            raise ValueError("READ_ONLY_EVIDENCE_REQUIRED")
        return self


class SOCModelResultReference(Contract):
    """Quality/Edge/DNS envelope. Predictions remain upstream, never observed evidence."""

    family: Literal["QUALITY", "EDGE", "DNS"]
    status: Literal["REPORTED", "FAILED", "NOT_INFERABLE", "UNSUPPORTED", "UNKNOWN"] = "UNKNOWN"
    output_contract: Literal["SecurityAIResult", "UNKNOWN"] = "UNKNOWN"
    result_id: UUID | None = None
    incident_id: UUID | None = None
    payload_sha256: SHA256 | None = None
    evidence_references: ReferenceIDs = ()

    @model_validator(mode="after")
    def result_metadata(self) -> Self:
        if self.status == "REPORTED":
            if (
                self.output_contract != "SecurityAIResult"
                or self.result_id is None
                or self.incident_id is None
                or self.payload_sha256 is None
                or not self.evidence_references
            ):
                raise ValueError("MODEL_RESULT_REFERENCE_REQUIRED")
        elif (
            self.output_contract != "UNKNOWN"
            or self.result_id is not None
            or self.incident_id is not None
            or self.payload_sha256 is not None
            or self.evidence_references
        ):
            raise ValueError("UNOBSERVED_MODEL_OUTPUT_MUST_BE_ABSENT")
        return self


class SecurityReport(Contract):
    report_version: Literal["security-report:v1"] = "security-report:v1"
    report_id: UUID
    agent_id: UUID
    harness_id: UUID
    binding: SOCBinding
    generated_at: AwareDatetime
    reporting_period_start: AwareDatetime
    reporting_period_end: AwareDatetime
    overall_risk: SecurityRisk = SecurityRisk.UNKNOWN
    agent_health: AgentHealth = AgentHealth.UNKNOWN
    detected_events: tuple[DetectedSecurityEvent, ...] = Field(default=(), max_length=64)
    assessment_summary: AssessmentSummary = Field(default_factory=AssessmentSummary)
    evidence_references: tuple[ReportEvidenceReference, ...] = Field(default=(), max_length=128)
    policy_status: ReportPolicyStatus = Field(default_factory=ReportPolicyStatus)
    investigations: tuple[ReadOnlyInvestigationResult, ...] = Field(default=(), max_length=32)
    model_results: tuple[SOCModelResultReference, ...] = Field(
        min_length=3,
        max_length=3,
        default_factory=lambda: tuple(
            SOCModelResultReference(family=family) for family in ("QUALITY", "EDGE", "DNS")
        ),
    )
    execution_evidence: ReportEvidence
    advisory_only: Literal[True] = True
    execution_authorized: Literal[False] = False

    @field_validator("generated_at", "reporting_period_start", "reporting_period_end")
    @classmethod
    def utc_period(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def report_boundaries(self) -> Self:
        if not self.reporting_period_start <= self.reporting_period_end <= self.generated_at:
            raise ValueError("REPORT_TIME_REVERSED")
        if (self.agent_id, self.harness_id, self.execution_evidence) != (
            self.binding.agent_id,
            self.binding.harness_id,
            self.binding.execution_evidence,
        ):
            raise ValueError("REPORT_BINDING_MISMATCH")
        if self.overall_risk != self.assessment_summary.risk:
            raise ValueError("RISK_MUST_RETAIN_UPSTREAM_ASSESSMENT")
        if len({r.reference_id for r in self.evidence_references}) != len(self.evidence_references):
            raise ValueError("DUPLICATE_EVIDENCE_ID")
        refs = {r.reference_id: r for r in self.evidence_references}
        for r in refs.values():
            if (r.agent_id, r.run_id, r.evidence) != (
                self.agent_id,
                self.binding.run_id,
                self.execution_evidence,
            ):
                raise ValueError("EVIDENCE_PROVENANCE_MISMATCH")
        groups = [
            (self.assessment_summary.evidence_references, "ASSESSMENT"),
            (self.policy_status.evidence_references, "POLICY"),
            (self.policy_status.audit_references, "AUDIT"),
        ]
        groups += [(e.evidence_references, "EVENT") for e in self.detected_events]
        groups += [(r.evidence_references, "READ_ONLY_TOOL") for r in self.investigations]
        groups += [(r.evidence_references, "MODEL_RESULT") for r in self.model_results]
        for ids, kind in groups:
            if len(set(ids)) != len(ids) or any(i not in refs or refs[i].kind != kind for i in ids):
                raise ValueError("EVIDENCE_MISSING_OR_WRONG_KIND")
        if len({e.event_id for e in self.detected_events}) != len(self.detected_events):
            raise ValueError("DUPLICATE_EVENT_ID")
        if sorted(m.family for m in self.model_results) != ["DNS", "EDGE", "QUALITY"]:
            raise ValueError("EXACTLY_THREE_MODEL_FAMILY_SLOTS_REQUIRED")
        summary = self.assessment_summary
        if summary.status == "REPORTED" and not any(
            refs[i].source_record_id == summary.assessment_id for i in summary.evidence_references
        ):
            raise ValueError("ASSESSMENT_SOURCE_RECORD_MISMATCH")
        for model in self.model_results:
            if model.status == "REPORTED" and not any(
                (refs[i].source_record_id, refs[i].source_sha256)
                == (model.result_id, model.payload_sha256)
                for i in model.evidence_references
            ):
                raise ValueError("MODEL_SOURCE_RECORD_MISMATCH")
        if len(self.model_dump_json().encode("utf-8")) > MAX_REPORT_BYTES:
            raise ValueError("REPORT_SIZE_LIMIT")
        return self

    @property
    def digest(self) -> str:
        # Include ALL timestamps, unlike semantic configuration fingerprints.
        return hashlib.sha256(self.model_dump_json().encode("utf-8")).hexdigest()


class SOCObservation(Contract):
    """Reported lifecycle is not a host process-exit acknowledgement."""

    report: SecurityReport
    runtime_state: Literal["RUNNING", "STOPPING", "EXITED", "FAILED", "UNKNOWN"] = "UNKNOWN"

    @model_validator(mode="after")
    def lifecycle_health(self) -> Self:
        permitted = {
            "FAILED": (AgentHealth.FAILED, AgentHealth.UNKNOWN),
            "EXITED": (AgentHealth.STOPPED, AgentHealth.UNKNOWN),
            "UNKNOWN": (AgentHealth.UNKNOWN,),
        }
        if (
            self.runtime_state in permitted
            and self.report.agent_health not in permitted[self.runtime_state]
        ):
            raise ValueError("SOC_LIFECYCLE_HEALTH_CONFLICT")
        return self
