"""Bounded, private memory report/audit store; no filesystem or audit-chain claim."""

from contextlib import contextmanager
from datetime import datetime
from threading import RLock
from typing import Literal
from uuid import UUID

from adaptive_agent_harness.contracts.reporting import (
    DeliveryCode,
    ReportAuditEvent,
    ReportEnvelope,
)
from adaptive_agent_harness.contracts.security_report import SecurityReport, SOCBinding
from adaptive_agent_harness.orchestration.security_reports import SecurityReportReceiver


class MemorySecurityReportStore:
    """Reuse the report receiver's schema/id ledger, with atomic memory audit publication."""

    def __init__(self, *, max_reports: int = 128, max_audit_events: int = 2048) -> None:
        if type(max_audit_events) is not int or not 1 <= max_audit_events <= 16384:
            raise ValueError("INVALID_AUDIT_CAPACITY")
        self.reports = SecurityReportReceiver(max_reports=max_reports)
        self._audit: list[ReportAuditEvent] = []
        self._max_audit = max_audit_events
        self._latest: dict[UUID, tuple[SecurityReport, datetime]] = {}
        self._accepted_at: dict[UUID, datetime] = {}
        self._lock = RLock()
        self._persistence_guard = None

    def require_audit_capacity(self) -> None:
        with self._lock:
            if len(self._audit) >= self._max_audit:
                raise ValueError("REPORT_AUDIT_CAPACITY")

    def append(self, *, now: datetime, source_id: UUID | None, code, **fields) -> ReportAuditEvent:
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            self.require_audit_capacity()
            event = ReportAuditEvent(
                sequence=len(self._audit) + 1,
                source_id=source_id,
                received_at=now,
                code=code,
                **fields,
            )
            self._audit.append(event)
            return event

    def audit(self) -> tuple[ReportAuditEvent, ...]:
        with self._lock:
            return tuple(self._audit)

    def latest(self, source_id: UUID) -> tuple[SecurityReport, datetime] | None:
        with self._lock:
            return self._latest.get(source_id)

    def accepted_at(self, report_id: UUID) -> datetime:
        with self._lock:
            return self._accepted_at[report_id]

    @contextmanager
    def _publication(self):
        with self._lock, self.reports.transaction():
            self.require_audit_capacity()
            size, latest, accepted = len(self._audit), self._latest.copy(), self._accepted_at.copy()
            try:
                yield
            except BaseException:
                del self._audit[size:]
                self._latest, self._accepted_at = latest, accepted
                raise

    def receive_delivery(
        self,
        payload: bytes,
        *,
        expected: SOCBinding,
        envelope: ReportEnvelope,
        report_id: UUID,
        now: datetime,
    ) -> Literal["ACCEPTED", "DUPLICATE"]:
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._publication():
            receipt = self.reports.receive(payload, expected=expected)
            report = self.reports.get(report_id, expected=expected)
            previous = self._latest.get(envelope.source.source_id)
            prior = previous[0] if previous else None
            self.append(
                now=now,
                source_id=envelope.source.source_id,
                code=DeliveryCode.ACCEPTED
                if receipt == "ACCEPTED"
                else DeliveryCode.REPORT_DUPLICATE,
                envelope_id=envelope.envelope_id,
                report_id=report.report_id,
                payload_sha256=envelope.payload_sha256,
                report_sha256=report.digest,
                risk_before=prior.overall_risk if prior else "UNKNOWN",
                risk_after=report.overall_risk,
                health_before=prior.agent_health if prior else "UNKNOWN",
                health_after=report.agent_health,
                state_after="FRESH" if receipt == "ACCEPTED" else "UNKNOWN",
            )
            # Only new reports advance liveness. Repeated IDs retain original acceptance time.
            if receipt == "ACCEPTED":
                self._latest[envelope.source.source_id] = (report, now)
                self._accepted_at[report_id] = now
            return receipt


class DeliveryReportSink:
    """Context-bound receiver facade injected into the existing SOC admission path."""

    def __init__(
        self,
        store: MemorySecurityReportStore,
        envelope: ReportEnvelope,
        report_id: UUID,
        now: datetime,
    ):
        self.store, self.envelope, self.report_id, self.now = store, envelope, report_id, now

    def receive(self, payload: bytes, *, expected: SOCBinding) -> Literal["ACCEPTED", "DUPLICATE"]:
        return self.store.receive_delivery(
            payload,
            expected=expected,
            envelope=self.envelope,
            report_id=self.report_id,
            now=self.now,
        )

    def get(self, report_id: UUID, *, expected: SOCBinding) -> SecurityReport:
        return self.store.reports.get(report_id, expected=expected)

    def __len__(self) -> int:
        return len(self.store.reports)
