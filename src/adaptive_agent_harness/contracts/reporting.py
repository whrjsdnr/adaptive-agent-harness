"""Local security-report delivery, collection policy and privacy-minimal audit."""

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, StrictInt, StrictStr, field_validator, model_validator

from .base import SHA256, Contract, content_hash
from .security_report import MAX_REPORT_BYTES, AgentHealth, SecurityRisk, SOCBinding

MAX_OBSERVATION_BYTES = MAX_REPORT_BYTES + 1024
HostReportState = Literal[
    "UNKNOWN",
    "QUEUED",
    "RESERVED",
    "STARTING",
    "RUNNING",
    "STOPPING",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
]


class ReportSourceIdentity(Contract):
    source_id: UUID
    binding: SOCBinding
    transport_evidence: Literal["SIMULATED", "LOCAL_UNAUTHENTICATED"] = "SIMULATED"
    authenticated_network: Literal[False] = False

    @model_validator(mode="after")
    def mock_boundary(self) -> Self:
        if (
            self.transport_evidence == "SIMULATED"
            and self.binding.execution_evidence != "SIMULATED"
        ):
            raise ValueError("LOCAL_MOCK_SOURCE_REQUIRES_SIMULATED_EVIDENCE")
        if (
            self.transport_evidence == "LOCAL_UNAUTHENTICATED"
            and self.binding.execution_evidence != "MEASURED"
        ):
            raise ValueError("LOCAL_RUNTIME_SOURCE_REQUIRES_MEASURED_BINDING")
        return self

    @property
    def fingerprint(self) -> str:
        return content_hash(self.model_dump(mode="json"))


class ReportEnvelope(Contract):
    envelope_id: UUID = Field(default_factory=uuid4)
    source: ReportSourceIdentity
    sequence: StrictInt = Field(ge=1, le=2**63 - 1)
    sent_at: AwareDatetime
    payload_sha256: SHA256
    payload_json: StrictStr = Field(max_length=MAX_OBSERVATION_BYTES)

    @field_validator("sent_at")
    @classmethod
    def utc_sent(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def bounded_payload(self) -> Self:
        raw = self.payload_json.encode("utf-8")
        if len(raw) > MAX_OBSERVATION_BYTES:
            raise ValueError("ENVELOPE_SIZE_LIMIT")
        if hashlib.sha256(raw).hexdigest() != self.payload_sha256:
            raise ValueError("PAYLOAD_HASH_MISMATCH")
        return self

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class DeliveryCode(StrEnum):
    ACCEPTED = "ACCEPTED"
    DELIVERY_DUPLICATE = "DELIVERY_DUPLICATE"
    REPORT_DUPLICATE = "REPORT_DUPLICATE"
    INVALID_ENVELOPE = "INVALID_ENVELOPE"
    PAYLOAD_TAMPERED = "PAYLOAD_TAMPERED"
    SOURCE_UNKNOWN = "SOURCE_UNKNOWN"
    IDENTITY_MISMATCH = "IDENTITY_MISMATCH"
    SEQUENCE_GAP = "SEQUENCE_GAP"
    SEQUENCE_CONFLICT = "SEQUENCE_CONFLICT"
    ENVELOPE_ID_REPLAY = "ENVELOPE_ID_REPLAY"
    STALE = "STALE"
    REPORT_INVALID = "REPORT_INVALID"
    REPORT_ID_CONFLICT = "REPORT_ID_CONFLICT"
    REPORT_OUT_OF_ORDER = "REPORT_OUT_OF_ORDER"
    HOST_NOT_RUNNING = "HOST_NOT_RUNNING"
    SOC_NOT_RUNNING = "SOC_NOT_RUNNING"
    CAPACITY = "CAPACITY"
    AUDIT_UNAVAILABLE = "AUDIT_UNAVAILABLE"
    TIMEOUT = "TIMEOUT"
    UNAVAILABLE = "UNAVAILABLE"
    TRANSPORT_FAILURE = "TRANSPORT_FAILURE"


ACK_CODES = frozenset(
    (DeliveryCode.ACCEPTED, DeliveryCode.DELIVERY_DUPLICATE, DeliveryCode.REPORT_DUPLICATE)
)
RETRY_CODES = frozenset(
    (DeliveryCode.TIMEOUT, DeliveryCode.UNAVAILABLE, DeliveryCode.TRANSPORT_FAILURE)
)


class ReportDeliveryReceipt(Contract):
    envelope_id: UUID
    source_id: UUID
    sequence: StrictInt = Field(ge=1, le=2**63 - 1)
    payload_sha256: SHA256
    received_at: AwareDatetime
    status: Literal["ACK", "NACK"]
    code: DeliveryCode
    report_id: UUID | None = None
    report_received_at: AwareDatetime | None = None
    audit_integrity: Literal["NOT_VERIFIED"] = "NOT_VERIFIED"

    @field_validator("received_at", "report_received_at")
    @classmethod
    def utc_receipt(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(UTC) if value is not None else None

    @model_validator(mode="after")
    def ack_binding(self) -> Self:
        if (self.status == "ACK") != (self.code in ACK_CODES):
            raise ValueError("ACK_CODE_MISMATCH")
        if self.status == "ACK":
            if self.report_id is None or self.report_received_at is None:
                raise ValueError("ACK_REQUIRES_REPORT_REFERENCE")
            if self.report_received_at > self.received_at:
                raise ValueError("ACK_TIME_REVERSED")
        elif self.report_id is not None or self.report_received_at is not None:
            raise ValueError("NACK_CANNOT_CLAIM_REPORT_ACCEPTANCE")
        return self


class ReportCollectionPolicy(Contract):
    interval_seconds: StrictInt = Field(default=60, ge=1, le=86400)
    grace_seconds: StrictInt = Field(default=5, ge=0, le=3600)
    max_retries: StrictInt = Field(default=1, ge=0, le=3)
    retry_seconds: StrictInt = Field(default=5, ge=1, le=60)


class ReportAuditEvent(Contract):
    sequence: StrictInt = Field(ge=1)
    source_id: UUID | None
    harness_id: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    agent_id: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    host_id: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    registration_sha256: SHA256 | None = Field(default=None, exclude_if=lambda v: v is None)
    envelope_id: UUID | None = None
    report_id: UUID | None = None
    payload_sha256: SHA256 | None = None
    report_sha256: SHA256 | None = None
    received_at: AwareDatetime
    code: (
        DeliveryCode
        | Literal[
            "REGISTERED",
            "REQUESTED",
            "HOST_CHANGED",
            "SOC_CHANGED",
            "PERIOD_CHANGED",
            "MISSED",
            "RECONCILED_ACK",
            "RECONCILIATION_UNKNOWN",
            "RECONCILIATION_CONFLICT",
            "RECOVERED",
            "HARNESS_REGISTERED",
        ]
    )
    stage: Literal["COLLECTOR", "SCHEDULER"] = "COLLECTOR"
    risk_before: SecurityRisk = SecurityRisk.UNKNOWN
    risk_after: SecurityRisk = SecurityRisk.UNKNOWN
    health_before: AgentHealth = AgentHealth.UNKNOWN
    health_after: AgentHealth = AgentHealth.UNKNOWN
    state_before: Literal["UNKNOWN", "FRESH", "STALE"] = "UNKNOWN"
    state_after: Literal["UNKNOWN", "FRESH", "STALE"] = "UNKNOWN"
    host_before: Literal[
        "UNKNOWN",
        "QUEUED",
        "RESERVED",
        "STARTING",
        "RUNNING",
        "STOPPING",
        "COMPLETED",
        "FAILED",
        "CANCELLED",
    ] = "UNKNOWN"
    host_after: Literal[
        "UNKNOWN",
        "QUEUED",
        "RESERVED",
        "STARTING",
        "RUNNING",
        "STOPPING",
        "COMPLETED",
        "FAILED",
        "CANCELLED",
    ] = "UNKNOWN"
    soc_before: Literal["UNKNOWN", "RUNNING", "STOPPING", "EXITED", "FAILED"] = "UNKNOWN"
    soc_after: Literal["UNKNOWN", "RUNNING", "STOPPING", "EXITED", "FAILED"] = "UNKNOWN"
    audit_integrity: Literal["NOT_VERIFIED"] = "NOT_VERIFIED"

    @field_validator("received_at")
    @classmethod
    def utc_audit(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class CentralReportSnapshot(Contract):
    source: ReportSourceIdentity
    host_state: HostReportState
    soc_state: Literal["RUNNING", "STOPPING", "EXITED", "FAILED", "UNKNOWN"]
    execution_state: HostReportState
    freshness: Literal["UNKNOWN", "FRESH", "STALE"]
    latest_report_id: UUID | None = None
    last_success_at: AwareDatetime | None = None
    reported_risk: SecurityRisk = SecurityRisk.UNKNOWN
    reported_health: AgentHealth = AgentHealth.UNKNOWN
    current_risk: SecurityRisk = SecurityRisk.UNKNOWN
    current_health: AgentHealth = AgentHealth.UNKNOWN
    missed_episodes: StrictInt = Field(ge=0)


class ReportScheduleSnapshot(Contract):
    source: ReportSourceIdentity
    policy: ReportCollectionPolicy
    state: Literal[
        "WAITING",
        "ACTIVE",
        "RETRYING",
        "FAILED",
        "DELIVERY_UNKNOWN",
        "PAUSED",
        "STOPPED",
        "HOST_UNKNOWN",
    ]
    requested_at: AwareDatetime | None = None
    last_attempt_at: AwareDatetime | None = None
    last_success_at: AwareDatetime | None = None
    next_report_at: AwareDatetime | None = None
    retry_at: AwareDatetime | None = None
    attempts: StrictInt = Field(ge=0, le=4)
    next_sequence: StrictInt = Field(ge=1, le=2**63 - 1)
    pending_envelope_id: UUID | None = None
    last_error: DeliveryCode | None = None
