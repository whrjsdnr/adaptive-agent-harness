"""Phase 7G integration traces. Mock review never authorizes a real runtime."""

import hashlib
from datetime import UTC, datetime
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, StrictBool, field_validator, model_validator

from .base import SHA256, Contract, content_hash
from .connections import (
    ConnectionSpecificationPlan,
    MockConnectionFixture,
    MockConnectionValidation,
)
from .hardware_planning import HardwareHarnessPlan
from .incubation import HarnessSpecification
from .profiles import AgentProfile, ResourceLimits, TargetProfile
from .reporting import CentralReportSnapshot, ReportCollectionPolicy, ReportScheduleSnapshot
from .scheduling import HarnessQueueSnapshot


def fingerprint(value: Contract) -> str:
    return content_hash(value.model_dump(mode="json"))


class MockWorkflowContext(Contract):
    workflow_id: UUID = Field(default_factory=uuid4)
    agent_id: UUID
    harness_id: UUID = Field(default_factory=uuid4)
    target_id: UUID
    run_id: UUID = Field(default_factory=uuid4)
    request_id: UUID = Field(default_factory=uuid4)
    source_sha256: SHA256
    agent_profile_sha256: SHA256
    target_sha256: SHA256
    requirement_report_sha256: SHA256
    harness_specification_sha256: SHA256
    harness_specification_kind: Literal[
        "HARDWARE_HARNESS_PLAN", "INERT_MOCK_HARNESS_SPECIFICATION"
    ] = "HARDWARE_HARNESS_PLAN"
    hardware_plan_sha256: SHA256 | None = Field(default=None, exclude_if=lambda v: v is None)
    connection_plan_sha256: SHA256
    execution_evidence: Literal["SIMULATED"] = "SIMULATED"
    verification_status: Literal["UNKNOWN"] = "UNKNOWN"
    real_execution_authorized: Literal[False] = False


class MockWorkflowPlan(Contract):
    context: MockWorkflowContext
    agent: AgentProfile
    target: TargetProfile
    hardware: HardwareHarnessPlan
    connections: ConnectionSpecificationPlan
    configuration_files: tuple[str, ...] = Field(default=(), max_length=32)
    mock_harness_specification: HarnessSpecification | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def context_binding(self) -> Self:
        c, a = self.context, self.agent
        spec = self.mock_harness_specification
        if spec is None:
            if (
                c.harness_specification_kind != "HARDWARE_HARNESS_PLAN"
                or c.hardware_plan_sha256 is not None
            ):
                raise ValueError("WORKFLOW_SPECIFICATION_KIND_MISMATCH")
        elif (
            c.harness_specification_kind != "INERT_MOCK_HARNESS_SPECIFICATION"
            or c.hardware_plan_sha256 != fingerprint(self.hardware)
            or (spec.agent_id, spec.harness_id, spec.target_id, spec.agent_source_sha256)
            != (a.agent_id, c.harness_id, self.target.target_id, a.source.content_sha256)
            or spec.argv != ("INERT_MOCK_ONLY",)
            or spec.environment_references
            or spec.base_image.value is not None
            or spec.execution_mode != a.requirements.execution_mode.value
        ):
            raise ValueError("WORKFLOW_INERT_SPECIFICATION_MISMATCH")
        if a.requirement_analysis is None or (
            c.agent_id,
            c.target_id,
            c.source_sha256,
            c.agent_profile_sha256,
            c.target_sha256,
            c.requirement_report_sha256,
            c.harness_specification_sha256,
            c.connection_plan_sha256,
        ) != (
            a.agent_id,
            self.target.target_id,
            a.source.content_sha256,
            fingerprint(a),
            fingerprint(self.target),
            fingerprint(a.requirement_analysis),
            fingerprint(spec) if spec is not None else fingerprint(self.hardware),
            fingerprint(self.connections),
        ):
            raise ValueError("WORKFLOW_CONTEXT_MISMATCH")
        return self


class MockHarnessBehavior(Contract):
    start_fails: StrictBool = False
    stop_confirmed: StrictBool = True


class MockWorkflowRequest(Contract):
    plan: MockWorkflowPlan
    limits: ResourceLimits
    fixtures: tuple[MockConnectionFixture, ...] = Field(default=(), max_length=128)
    behavior: MockHarnessBehavior = Field(default_factory=MockHarnessBehavior)
    reporting_policy: ReportCollectionPolicy = Field(default_factory=ReportCollectionPolicy)
    soc_revision: str = Field(pattern=r"^[0-9a-f]{40}$", strict=True)
    scope: Literal["INERT_MOCK_ONLY"] = "INERT_MOCK_ONLY"

    @model_validator(mode="after")
    def candidate_budget(self) -> Self:
        spec = self.plan.mock_harness_specification
        if spec is not None and (
            spec.resource_limits is None
            or fingerprint(spec.resource_limits) != fingerprint(self.limits)
        ):
            raise ValueError("MOCK_SELECTED_RESOURCE_BUDGET_MISMATCH")
        return self

    @property
    def digest(self) -> str:
        # Exact review includes business fields in arbitrary fixture records, including
        # records that happen to use schema_version/created_at keys themselves.
        return hashlib.sha256(self.model_dump_json().encode("utf-8")).hexdigest()


class MockWorkflowReview(Contract):
    """Caller declaration bound to the complete inert request, not a security approval."""

    review_id: UUID = Field(default_factory=uuid4)
    request_sha256: SHA256
    connection_ids: tuple[UUID, ...] = Field(default=(), max_length=128)
    scope: Literal["INERT_MOCK_ONLY"] = "INERT_MOCK_ONLY"
    real_execution_authorized: Literal[False] = False

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len(set(self.connection_ids)) != len(self.connection_ids):
            raise ValueError("DUPLICATE_REVIEW_CONNECTION")
        return self


class MockWorkflowEvent(Contract):
    sequence: int = Field(ge=1, le=256, strict=True)
    context_sha256: SHA256
    at: AwareDatetime
    stage: Literal[
        "ANALYSIS",
        "HARDWARE",
        "CONNECTION_PLAN",
        "MOCK_VALIDATION",
        "QUEUE",
        "START",
        "REPORTING",
        "CANCEL",
        "FINISH",
    ]
    outcome: Literal["STATIC", "SIMULATED", "BLOCKED", "UNKNOWN"]
    artifact_sha256: SHA256 | None = None
    evidence: Literal["SIMULATED"] = "SIMULATED"

    @field_validator("at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class MockWorkflowSnapshot(Contract):
    context: MockWorkflowContext
    request_sha256: SHA256
    review_id: UUID
    connection_validation: MockConnectionValidation
    queue: HarnessQueueSnapshot
    schedule: ReportScheduleSnapshot | None = None
    reporting: CentralReportSnapshot | None = None
    security_report_id: UUID | None = None
    execution_status: Literal[
        "QUEUED", "RESERVED", "STARTING", "RUNNING", "COMPLETED", "FAILED", "CANCELLED", "UNKNOWN"
    ]
    verification_status: Literal["UNKNOWN"] = "UNKNOWN"
    execution_evidence: Literal["SIMULATED"] = "SIMULATED"
    real_execution_authorized: Literal[False] = False
    audit_integrity: Literal["NOT_VERIFIED"] = "NOT_VERIFIED"
    events: tuple[MockWorkflowEvent, ...] = Field(max_length=256)

    @model_validator(mode="after")
    def trace(self) -> Self:
        c, q = self.context, self.queue.request
        if (q.harness_id, q.run_id, q.request_id) != (c.harness_id, c.run_id, c.request_id):
            raise ValueError("WORKFLOW_QUEUE_MISMATCH")
        v = self.connection_validation
        if (
            v.agent_source_sha256,
            v.analysis_sha256,
            v.harness_plan_sha256,
            v.connection_plan_sha256,
            v.target_sha256,
        ) != (
            c.source_sha256,
            c.requirement_report_sha256,
            c.hardware_plan_sha256 or c.harness_specification_sha256,
            c.connection_plan_sha256,
            c.target_sha256,
        ):
            raise ValueError("WORKFLOW_VALIDATION_CONTEXT_MISMATCH")
        if self.execution_status != self.queue.state and not (
            self.execution_status == "UNKNOWN" and self.queue.reservation_held
        ):
            raise ValueError("WORKFLOW_EXECUTION_STATE_MISMATCH")
        if any(e.context_sha256 != fingerprint(c) for e in self.events) or [
            e.sequence for e in self.events
        ] != list(range(1, len(self.events) + 1)):
            raise ValueError("WORKFLOW_EVENT_CONTEXT_MISMATCH")
        for report in (self.reporting, self.schedule):
            if report is not None:
                b = report.source.binding
                if (b.agent_id, b.harness_id, b.run_id, b.request_id, b.agent_source_sha256) != (
                    c.agent_id,
                    c.harness_id,
                    c.run_id,
                    c.request_id,
                    c.source_sha256,
                ):
                    raise ValueError("WORKFLOW_REPORT_CONTEXT_MISMATCH")
        if self.security_report_id != (self.reporting.latest_report_id if self.reporting else None):
            raise ValueError("WORKFLOW_REPORT_ID_MISMATCH")
        return self
