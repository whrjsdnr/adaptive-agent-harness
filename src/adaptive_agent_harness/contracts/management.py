"""Single-host Mock registration and read-only central views; no execution authority."""

from datetime import UTC, datetime
from typing import Literal, Self, get_args
from uuid import UUID

from pydantic import AwareDatetime, Field, field_validator, model_validator

from .base import Contract
from .mock_workflow import MockWorkflowSnapshot
from .profiles import ResourceLimits
from .scheduling import HostReservationSnapshot
from .security_report import AgentHealth, SecurityReport, SecurityRisk

ExecutionState = Literal[
    "UNKNOWN", "QUEUED", "RESERVED", "STARTING", "RUNNING", "COMPLETED", "FAILED", "CANCELLED"
]


class HarnessRegistration(Contract):
    harness_id: UUID
    agent_id: UUID
    host_id: UUID
    resource_budget: ResourceLimits
    registered_at: AwareDatetime
    execution_evidence: Literal["SIMULATED", "STATIC"] = "SIMULATED"
    verification_status: Literal["UNKNOWN", "STATIC_VERIFIED"] = "UNKNOWN"
    real_execution_authorized: Literal[False] = False

    @field_validator("registered_at")
    @classmethod
    def utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def budget(self) -> Self:
        if self.resource_budget.cpu_cores is None or self.resource_budget.ram_bytes is None:
            raise ValueError("EXPLICIT_REGISTRY_BUDGET_REQUIRED")
        return self


class HarnessRegistryState(Contract):
    """Registrations only; run/report/reservation state remains in existing engines."""

    host_id: UUID
    max_harnesses: int = Field(default=32, ge=1, le=64, strict=True)
    registrations: tuple[HarnessRegistration, ...] = Field(default=(), max_length=64)

    @model_validator(mode="after")
    def unique_host_bindings(self) -> Self:
        if len(self.registrations) > self.max_harnesses:
            raise ValueError("HARNESS_REGISTRY_CAPACITY")
        ids = [r.harness_id for r in self.registrations]
        if len(set(ids)) != len(ids):
            raise ValueError("DUPLICATE_HARNESS_REGISTRATION")
        if any(r.host_id != self.host_id for r in self.registrations):
            raise ValueError("SINGLE_HOST_REGISTRY_REQUIRED")
        return self


class ManagedHarnessSnapshot(Contract):
    registration: HarnessRegistration
    observed_at: AwareDatetime
    workflow_ids: tuple[UUID, ...] = Field(max_length=64)
    current_workflow: MockWorkflowSnapshot | None = None
    execution_status: ExecutionState = "UNKNOWN"
    reservations: dict[UUID, ResourceLimits] = Field(default_factory=dict, max_length=64)
    latest_security_report: SecurityReport | None = None
    last_report_at: AwareDatetime | None = None
    latest_report_is_current_run: bool = False
    current_risk: SecurityRisk = SecurityRisk.UNKNOWN
    current_health: AgentHealth = AgentHealth.UNKNOWN
    report_freshness: Literal["UNKNOWN", "FRESH", "STALE"] = "UNKNOWN"
    missed_episodes: int = Field(default=0, ge=0, strict=True)
    bookkeeping_only: Literal[True] = True
    execution_evidence: Literal["SIMULATED"] = "SIMULATED"
    verification_status: Literal["UNKNOWN"] = "UNKNOWN"
    real_execution_authorized: Literal[False] = False

    @model_validator(mode="after")
    def current_context(self) -> Self:
        current = self.current_workflow
        if current is None:
            if self.workflow_ids or self.reservations or self.execution_status != "UNKNOWN":
                raise ValueError("UNSTARTED_REGISTRY_STATE_MISMATCH")
        elif (
            not self.workflow_ids
            or current.context.workflow_id != self.workflow_ids[-1]
            or current.context.harness_id != self.registration.harness_id
            or current.context.agent_id != self.registration.agent_id
            or current.execution_status != self.execution_status
        ):
            raise ValueError("MANAGED_WORKFLOW_BINDING_MISMATCH")
        if len(self.workflow_ids) != len(set(self.workflow_ids)):
            raise ValueError("DUPLICATE_MANAGED_WORKFLOW")
        expected_reservations = (
            {current.context.run_id: current.queue.request.limits}
            if current and current.queue.reservation_held
            else {}
        )
        if self.reservations != expected_reservations:
            raise ValueError("MANAGED_RESERVATION_MISMATCH")
        reporting = current.reporting if current else None
        if (
            self.current_risk,
            self.current_health,
            self.report_freshness,
            self.missed_episodes,
        ) != (
            reporting.current_risk if reporting else "UNKNOWN",
            reporting.current_health if reporting else "UNKNOWN",
            reporting.freshness if reporting else "UNKNOWN",
            reporting.missed_episodes if reporting else 0,
        ):
            raise ValueError("MANAGED_SECURITY_STATE_MISMATCH")
        report = self.latest_security_report
        if (report is None) != (self.last_report_at is None):
            raise ValueError("MANAGED_REPORT_TIME_MISMATCH")
        if report and (
            report.harness_id != self.registration.harness_id
            or report.agent_id != self.registration.agent_id
        ):
            raise ValueError("MANAGED_REPORT_BINDING_MISMATCH")
        if report and not report.generated_at <= self.last_report_at <= self.observed_at:
            raise ValueError("MANAGED_REPORT_TIME_MISMATCH")
        if self.latest_report_is_current_run != bool(
            report and current and report.binding.run_id == current.context.run_id
        ):
            raise ValueError("MANAGED_REPORT_RUN_MISMATCH")
        if self.latest_report_is_current_run and report.report_id != current.security_report_id:
            raise ValueError("MANAGED_REPORT_ID_MISMATCH")
        return self


class ManagedHostSnapshot(Contract):
    host_id: UUID
    observed_at: AwareDatetime
    harnesses: tuple[ManagedHarnessSnapshot, ...] = Field(max_length=64)
    resources: HostReservationSnapshot
    fifo_request_ids: tuple[UUID, ...] = Field(max_length=256)
    state_counts: dict[ExecutionState, int]
    risk_counts: dict[SecurityRisk, int]
    health_counts: dict[AgentHealth, int]
    freshness_counts: dict[Literal["UNKNOWN", "FRESH", "STALE"], int]
    unknown_execution_harness_ids: tuple[UUID, ...]
    unknown_security_harness_ids: tuple[UUID, ...]
    execution_evidence: Literal["SIMULATED"] = "SIMULATED"
    verification_status: Literal["UNKNOWN"] = "UNKNOWN"
    real_execution_authorized: Literal[False] = False
    audit_integrity: Literal["NOT_VERIFIED"] = "NOT_VERIFIED"

    @model_validator(mode="after")
    def counted_once(self) -> Self:
        ids = [h.registration.harness_id for h in self.harnesses]
        if len(ids) != len(set(ids)) or any(
            h.registration.host_id != self.host_id for h in self.harnesses
        ):
            raise ValueError("CENTRAL_HOST_BINDING_MISMATCH")
        for actual, expected in (
            (set(self.state_counts), set(get_args(ExecutionState))),
            (set(self.risk_counts), set(SecurityRisk)),
            (set(self.health_counts), set(AgentHealth)),
            (set(self.freshness_counts), {"UNKNOWN", "FRESH", "STALE"}),
        ):
            if actual != expected:
                raise ValueError("CENTRAL_AGGREGATION_KEYS_MISMATCH")
        for counts, field in (
            (self.state_counts, "execution_status"),
            (self.risk_counts, "current_risk"),
            (self.health_counts, "current_health"),
            (self.freshness_counts, "report_freshness"),
        ):
            if sum(counts.values()) != len(ids) or any(
                type(count) is not int
                or count < 0
                or count != sum(getattr(h, field) == key for h in self.harnesses)
                for key, count in counts.items()
            ):
                raise ValueError("CENTRAL_AGGREGATION_MISMATCH")
        reservations = [
            (key, value) for h in self.harnesses for key, value in h.reservations.items()
        ]
        if (
            len({key for key, _ in reservations}) != len(reservations)
            or dict(reservations) != self.resources.reservations
        ):
            raise ValueError("CENTRAL_RESERVATION_MISMATCH")
        if self.unknown_execution_harness_ids != tuple(
            h.registration.harness_id for h in self.harnesses if h.execution_status == "UNKNOWN"
        ) or self.unknown_security_harness_ids != tuple(
            h.registration.harness_id for h in self.harnesses if h.current_risk == "UNKNOWN"
        ):
            raise ValueError("CENTRAL_UNKNOWN_INDEX_MISMATCH")
        return self
