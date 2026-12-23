"""Private, bounded restart contracts. No executable handles or new execution authority."""

from decimal import Decimal
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .connections import MockConnectionValidation
from .management import HarnessRegistryState
from .mock_workflow import (
    MockWorkflowEvent,
    MockWorkflowRequest,
    MockWorkflowReview,
    MockWorkflowSnapshot,
)
from .profiles import HostProfile, ResourceLimits
from .reporting import (
    ReportAuditEvent,
    ReportCollectionPolicy,
    ReportDeliveryReceipt,
    ReportEnvelope,
    ReportScheduleSnapshot,
    ReportSourceIdentity,
)
from .scheduling import HarnessQueueSnapshot, HostReservationSnapshot, HostResourceAvailability
from .security_report import SecurityReport, SOCObservation


class StoredRuntime(Contract):
    run_id: UUID
    state: Literal["STARTING", "RUNNING", "UNKNOWN", "STOPPED", "FINISHED", "FAILED"]
    limits: ResourceLimits
    error_code: (
        Literal["START_FAILED", "STOP_UNCONFIRMED", "RECOVERY_REQUIRED", "RUNTIME_UNCONFIRMED"]
        | None
    ) = None
    exit_code: int | None = Field(default=None, strict=True)


class HostCheckpoint(Contract):
    capacity: ResourceLimits
    availability: HostResourceAvailability
    host_profile: HostProfile | None = None
    max_concurrent: int = Field(ge=1, le=32, strict=True)
    max_queue_size: int = Field(ge=1, le=256, strict=True)
    max_retained_requests: int = Field(ge=1, le=10000, strict=True)
    availability_enforced: bool
    allow_priority: bool = Field(default=False, strict=True, exclude_if=lambda v: not v)
    requests: tuple[HarnessQueueSnapshot, ...] = Field(max_length=10000)
    fifo: tuple[UUID, ...] = Field(max_length=256)
    runtimes: tuple[StoredRuntime, ...] = Field(max_length=10000)
    reservations: dict[UUID, ResourceLimits]

    @model_validator(mode="after")
    def coherent(self) -> Self:
        requests = {r.request.request_id: r for r in self.requests}
        if not self.allow_priority and any(r.request.priority for r in self.requests):
            raise ValueError("PERSISTED_PRIORITY_POLICY_REQUIRED")
        runs = {r.request.run_id: r for r in self.requests}
        runtimes = {r.run_id: r for r in self.runtimes}
        if len(requests) != len(self.requests) or len(runs) != len(self.requests):
            raise ValueError("DUPLICATE_PERSISTED_REQUEST")
        if len(runtimes) != len(self.runtimes):
            raise ValueError("DUPLICATE_PERSISTED_RUNTIME")
        if not set(runtimes) <= set(runs):
            raise ValueError("PERSISTED_RUNTIME_WITHOUT_REQUEST")
        if tuple(r.sequence for r in self.requests) != tuple(range(1, len(requests) + 1)):
            raise ValueError("PERSISTED_FIFO_SEQUENCE_INVALID")
        queued = sorted(
            (r for r in self.requests if r.state == "QUEUED"),
            key=lambda r: (-r.request.priority, r.sequence),
        )
        if self.fifo != tuple(r.request.request_id for r in queued):
            raise ValueError("PERSISTED_FIFO_ORDER_INVALID")
        if len(self.requests) > self.max_retained_requests:
            raise ValueError("PERSISTED_REQUEST_CAPACITY")
        if (
            self.max_queue_size > self.max_retained_requests
            or sum(r.state in ("QUEUED", "RESERVED", "STARTING") for r in self.requests)
            > self.max_queue_size
        ):
            raise ValueError("PERSISTED_QUEUE_CAPACITY")
        for run_id, request in runs.items():
            if request.reservation_held != (run_id in self.reservations):
                raise ValueError("PERSISTED_RESERVATION_MISMATCH")
            runtime = runtimes.get(run_id)
            if request.state in ("STARTING", "RUNNING") and (
                runtime is None or runtime.state not in ("STARTING", "RUNNING", "UNKNOWN")
            ):
                raise ValueError("PERSISTED_RUNTIME_MISMATCH")
            if runtime and runtime.limits != request.request.limits:
                raise ValueError("PERSISTED_RUNTIME_LIMIT_MISMATCH")
            if request.state in ("QUEUED", "RESERVED") and runtime is not None:
                raise ValueError("PERSISTED_UNSTARTED_RUNTIME")
            if (
                request.state in ("COMPLETED", "FAILED", "CANCELLED")
                and runtime is not None
                and runtime.state not in ("STOPPED", "FINISHED", "FAILED")
            ):
                raise ValueError("PERSISTED_TERMINAL_RUNTIME_MISMATCH")
        for run_id, limits in self.reservations.items():
            request, runtime = runs.get(run_id), runtimes.get(run_id)
            expected = request.request.limits if request else runtime.limits if runtime else None
            if expected != limits:
                raise ValueError("PERSISTED_RESERVATION_LIMIT_MISMATCH")
        HostReservationSnapshot(
            configured_capacity=self.capacity,
            host_profile_sha256=None,
            availability=self.availability,
            reservations=self.reservations,
            reserved_cpu_cores=float(
                sum((Decimal(str(r.cpu_cores)) for r in self.reservations.values()), Decimal(0))
            ),
            reserved_ram_bytes=sum(r.ram_bytes for r in self.reservations.values()),
            max_concurrent=self.max_concurrent,
        )
        return self


class StoredSource(Contract):
    identity: ReportSourceIdentity
    policy: ReportCollectionPolicy
    active_since: AwareDatetime | None
    last_host: Literal[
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
    last_soc: Literal["UNKNOWN", "RUNNING", "STOPPING", "EXITED", "FAILED"]
    stale: bool
    missed: int = Field(ge=0, strict=True)
    next_sequence: int = Field(ge=1, le=8193, strict=True)
    observation: SOCObservation | None
    observed_at: AwareDatetime | None
    last_generated: AwareDatetime | None
    terminal: bool


class StoredDelivery(Contract):
    envelope_sha256: SHA256
    receipt: ReportDeliveryReceipt


class StoredLatestReport(Contract):
    source_id: UUID
    report_id: UUID
    accepted_at: AwareDatetime


class ReportCheckpoint(Contract):
    max_reports: int = Field(ge=1, le=4096, strict=True)
    max_audit: int = Field(ge=1, le=16384, strict=True)
    max_sources: int = Field(ge=1, le=256, strict=True)
    max_deliveries: int = Field(ge=1, le=8192, strict=True)
    max_age: int = Field(ge=1, le=86400, strict=True)
    last_clock: AwareDatetime | None
    sources: tuple[StoredSource, ...] = Field(max_length=256)
    reports: tuple[SecurityReport, ...] = Field(max_length=4096)
    audit: tuple[ReportAuditEvent, ...] = Field(max_length=16384)
    accepted_at: dict[UUID, AwareDatetime]
    latest: tuple[StoredLatestReport, ...] = Field(max_length=256)
    deliveries: tuple[StoredDelivery, ...] = Field(max_length=8192)
    last_receipts: dict[UUID, ReportDeliveryReceipt] = Field(default_factory=dict, max_length=256)

    @model_validator(mode="after")
    def coherent(self) -> Self:
        sources = {s.identity.source_id: s for s in self.sources}
        reports = {r.report_id: r for r in self.reports}
        if len(sources) != len(self.sources) or len(reports) != len(self.reports):
            raise ValueError("DUPLICATE_PERSISTED_REPORT_OR_SOURCE")
        if len(sources) > self.max_sources or len(reports) > self.max_reports:
            raise ValueError("PERSISTED_REPORT_CAPACITY")
        if len(self.audit) > self.max_audit or len(self.deliveries) > self.max_deliveries:
            raise ValueError("PERSISTED_LEDGER_CAPACITY")
        if tuple(e.sequence for e in self.audit) != tuple(range(1, len(self.audit) + 1)):
            raise ValueError("PERSISTED_AUDIT_SEQUENCE_INVALID")
        if set(self.accepted_at) != set(reports):
            raise ValueError("PERSISTED_ACCEPTANCE_MISMATCH")
        if any(
            key not in sources or receipt.source_id != key
            for key, receipt in self.last_receipts.items()
        ):
            raise ValueError("PERSISTED_LAST_RECEIPT_BINDING_MISMATCH")
        keys, envelopes = set(), set()
        for delivery in self.deliveries:
            receipt = delivery.receipt
            key = (receipt.source_id, receipt.sequence)
            if key in keys or receipt.envelope_id in envelopes or receipt.status != "ACK":
                raise ValueError("PERSISTED_DELIVERY_DUPLICATE_OR_NACK")
            keys.add(key)
            envelopes.add(receipt.envelope_id)
            source, report = sources.get(receipt.source_id), reports.get(receipt.report_id)
            if (
                source is None
                or report is None
                or report.binding != source.identity.binding
                or receipt.report_received_at != self.accepted_at[report.report_id]
            ):
                raise ValueError("PERSISTED_RECEIPT_BINDING_MISMATCH")
        for source_id, source in sources.items():
            if {n for sid, n in keys if sid == source_id} != set(range(1, source.next_sequence)):
                raise ValueError("PERSISTED_DELIVERY_SEQUENCE_INVALID")
            if (
                source.observation is not None
                and source.observation.report.binding != source.identity.binding
            ):
                raise ValueError("PERSISTED_OBSERVATION_BINDING_MISMATCH")
        ledger = {(d.receipt.source_id, d.receipt.sequence): d.receipt for d in self.deliveries}
        for source_id, receipt in self.last_receipts.items():
            if receipt.status == "ACK":
                accepted = ledger.get((source_id, receipt.sequence))
                if accepted is None or (
                    receipt.envelope_id,
                    receipt.payload_sha256,
                    receipt.report_id,
                    receipt.report_received_at,
                ) != (
                    accepted.envelope_id,
                    accepted.payload_sha256,
                    accepted.report_id,
                    accepted.report_received_at,
                ):
                    raise ValueError("PERSISTED_LAST_ACK_UNCORROBORATED")
        if len({x.source_id for x in self.latest}) != len(self.latest):
            raise ValueError("DUPLICATE_LATEST_REPORT")
        for latest in self.latest:
            source, report = sources.get(latest.source_id), reports.get(latest.report_id)
            if (
                source is None
                or report is None
                or report.binding != source.identity.binding
                or latest.accepted_at != self.accepted_at[report.report_id]
            ):
                raise ValueError("PERSISTED_LATEST_REPORT_MISMATCH")
        return self


class StoredSchedule(Contract):
    snapshot: ReportScheduleSnapshot
    pending: ReportEnvelope | None

    @model_validator(mode="after")
    def coherent(self) -> Self:
        snapshot, pending = self.snapshot, self.pending
        if snapshot.pending_envelope_id != (pending.envelope_id if pending else None):
            raise ValueError("PERSISTED_OUTBOX_MISMATCH")
        if pending and (
            pending.source != snapshot.source or pending.sequence != snapshot.next_sequence
        ):
            raise ValueError("PERSISTED_OUTBOX_BINDING_MISMATCH")
        if pending:
            observation = SOCObservation.model_validate_json(pending.payload_json)
            if observation.report.binding != pending.source.binding:
                raise ValueError("PERSISTED_PENDING_PAYLOAD_BINDING_MISMATCH")
        return self


class StoredMockWorkflow(Contract):
    request: MockWorkflowRequest
    review: MockWorkflowReview
    validation: MockConnectionValidation
    identity: ReportSourceIdentity
    observation: SOCObservation | None
    events: tuple[MockWorkflowEvent, ...] = Field(max_length=256)
    registered: bool


class PersistentHarnessState(Contract):
    format_version: Literal[1] = 1
    execution_evidence: Literal["SIMULATED"] = "SIMULATED"
    real_execution_authorized: Literal[False] = False
    clock: AwareDatetime
    host: HostCheckpoint
    reports: ReportCheckpoint
    schedules: tuple[StoredSchedule, ...] = Field(max_length=256)
    workflows: tuple[StoredMockWorkflow, ...] = Field(max_length=64)
    max_workflows: int = Field(ge=1, le=64, strict=True)
    max_events: int = Field(ge=8, le=256, strict=True)
    transport_faults: tuple[Literal["PASS", "DROP_BEFORE", "DROP_ACK"], ...] = Field(max_length=16)
    management: HarnessRegistryState | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def bindings(self) -> Self:
        requests = {r.request.request_id: r for r in self.host.requests}
        sources = {s.identity.source_id: s for s in self.reports.sources}
        schedules = {s.snapshot.source.source_id: s for s in self.schedules}
        ids = set()
        if len(schedules) != len(self.schedules) or set(schedules) != set(sources):
            raise ValueError("PERSISTED_SCHEDULE_REGISTRY_MISMATCH")
        if len(self.workflows) > self.max_workflows or len(self.workflows) != len(requests):
            raise ValueError("PERSISTED_WORKFLOW_CAPACITY_OR_REQUEST_MISMATCH")
        for entry in self.workflows:
            context = entry.request.plan.context
            if context.workflow_id in ids or entry.review.request_sha256 != entry.request.digest:
                raise ValueError("PERSISTED_WORKFLOW_REVIEW_MISMATCH")
            ids.add(context.workflow_id)
            request = requests.get(context.request_id)
            binding = entry.identity.binding
            if request is None or (
                request.request.run_id,
                request.request.harness_id,
                request.request.limits,
            ) != (context.run_id, context.harness_id, entry.request.limits):
                raise ValueError("PERSISTED_HOST_WORKFLOW_MISMATCH")
            if (binding.run_id, binding.request_id, binding.agent_id, binding.harness_id) != (
                context.run_id,
                context.request_id,
                context.agent_id,
                context.harness_id,
            ) or binding.agent_source_sha256 != context.source_sha256:
                raise ValueError("PERSISTED_SOURCE_BINDING_MISMATCH")
            if binding.soc_revision != entry.request.soc_revision:
                raise ValueError("PERSISTED_REVISION_BINDING_MISMATCH")
            # Reuse the existing workflow trace/validation-context invariants.
            MockWorkflowSnapshot(
                context=context,
                request_sha256=entry.review.request_sha256,
                review_id=entry.review.review_id,
                connection_validation=entry.validation,
                queue=request,
                execution_status=request.state,
                events=entry.events,
            )
            if entry.registered:
                source = sources.get(entry.identity.source_id)
                schedule = schedules.get(entry.identity.source_id)
                if source is None or source.identity != entry.identity or schedule is None:
                    raise ValueError("PERSISTED_WORKFLOW_REGISTRY_MISMATCH")
                if (
                    schedule.snapshot.source != source.identity
                    or schedule.snapshot.policy != source.policy
                ):
                    raise ValueError("PERSISTED_SCHEDULE_POLICY_MISMATCH")
                expected_sequence = schedule.snapshot.next_sequence
                # An explicit inbound receive may lead the local sender. Never advance
                # its sequence from that fact; a sender ahead of durable receipts is invalid.
                if expected_sequence > source.next_sequence:
                    raise ValueError("PERSISTED_SENDER_RECEIVER_SEQUENCE_MISMATCH")
            elif entry.identity.source_id in sources:
                raise ValueError("PERSISTED_UNREGISTERED_SOURCE")
            if len(entry.events) > self.max_events:
                raise ValueError("PERSISTED_WORKFLOW_EVENT_CAPACITY")
            if (
                entry.observation is not None
                and entry.observation.report.binding != entry.identity.binding
            ):
                raise ValueError("PERSISTED_MAILBOX_BINDING_MISMATCH")
        if self.reports.last_clock is not None and self.clock < self.reports.last_clock:
            raise ValueError("PERSISTED_CLOCK_REVERSED")
        if self.management is not None:
            self._registry_bindings()
        return self

    def _registry_bindings(self) -> None:
        from .mock_workflow import fingerprint

        registry = self.management
        entries = {r.harness_id: r for r in registry.registrations}
        registrations = [e for e in self.reports.audit if e.code == "HARNESS_REGISTERED"]
        if len(registrations) != len(entries):
            raise ValueError("PERSISTED_REGISTRY_AUDIT_MISMATCH")
        for entry in entries.values():
            if any(
                getattr(entry.resource_budget, field) > getattr(self.host.capacity, field)
                for field in ("cpu_cores", "ram_bytes")
            ):
                raise ValueError("REGISTRY_BUDGET_EXCEEDS_HOST")
            audit = [e for e in registrations if e.harness_id == entry.harness_id]
            if len(audit) != 1 or (
                audit[0].agent_id,
                audit[0].host_id,
                audit[0].registration_sha256,
            ) != (entry.agent_id, registry.host_id, fingerprint(entry)):
                raise ValueError("PERSISTED_REGISTRY_AUDIT_MISMATCH")
        active = set()
        requests = {q.request.request_id: q for q in self.host.requests}
        for workflow in self.workflows:
            context = workflow.request.plan.context
            entry = entries.get(context.harness_id)
            if entry is None or context.agent_id != entry.agent_id:
                raise ValueError("PERSISTED_HARNESS_REGISTRATION_MISMATCH")
            if any(
                getattr(workflow.request.limits, field) > getattr(entry.resource_budget, field)
                for field in ("cpu_cores", "ram_bytes")
            ):
                raise ValueError("PERSISTED_HARNESS_BUDGET_MISMATCH")
            if requests[context.request_id].state in ("QUEUED", "RESERVED", "STARTING", "RUNNING"):
                if entry.harness_id in active:
                    raise ValueError("HARNESS_ALREADY_ACTIVE")
                active.add(entry.harness_id)


class DeliveryReconciliation(Contract):
    source_id: UUID
    envelope_sha256: SHA256
    status: Literal["ACK_RECORDED", "DELIVERY_UNKNOWN", "CONFLICT"]
    reconciled_at: AwareDatetime
    receipt: ReportDeliveryReceipt | None = None
    automatic_retry: Literal[False] = False
    execution_evidence: Literal["SIMULATED", "LOCAL_UNAUTHENTICATED"] = "SIMULATED"

    @model_validator(mode="after")
    def receipt_status(self) -> Self:
        if (self.status == "ACK_RECORDED") != (self.receipt is not None):
            raise ValueError("RECONCILIATION_RECEIPT_MISMATCH")
        if self.receipt is not None and (
            self.receipt.status != "ACK" or self.receipt.source_id != self.source_id
        ):
            raise ValueError("RECONCILIATION_RECEIPT_MISMATCH")
        return self
