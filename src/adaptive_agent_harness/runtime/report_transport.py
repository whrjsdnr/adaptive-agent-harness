"""Inert local delivery ports. No sockets, authentication claims or automatic retries."""

from collections import deque
from datetime import UTC, datetime
from threading import RLock
from typing import Protocol

from adaptive_agent_harness.contracts.reporting import ReportDeliveryReceipt, ReportEnvelope


class ReportClock(Protocol):
    def now(self) -> datetime: ...


class UTCReportClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class ReportEndpoint(Protocol):
    def receive(self, envelope: ReportEnvelope) -> ReportDeliveryReceipt: ...


class LocalReportTransport(Protocol):
    def send(self, envelope: ReportEnvelope) -> ReportDeliveryReceipt: ...


class InMemoryReportTransport:
    """One synchronous attempt. Faults are explicit bounded Mock fixtures, not real timeouts."""

    def __init__(
        self, endpoint: ReportEndpoint, clock: ReportClock, *, faults: tuple[str, ...] = ()
    ):
        if len(faults) > 16 or any(f not in ("PASS", "DROP_BEFORE", "DROP_ACK") for f in faults):
            raise ValueError("INVALID_MOCK_TRANSPORT_FAULTS")
        self._endpoint, self._clock = endpoint, clock
        self._faults = deque(faults)
        self._lock = RLock()
        self._persistence_guard = None

    def send(self, envelope: ReportEnvelope) -> ReportDeliveryReceipt:
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            fault = self._faults.popleft() if self._faults else "PASS"
            receipt = None if fault == "DROP_BEFORE" else self._endpoint.receive(envelope)
            if fault in ("DROP_BEFORE", "DROP_ACK"):
                return ReportDeliveryReceipt(
                    envelope_id=envelope.envelope_id,
                    source_id=envelope.source.source_id,
                    sequence=envelope.sequence,
                    payload_sha256=envelope.payload_sha256,
                    received_at=self._clock.now(),
                    status="NACK",
                    code="TIMEOUT",
                )
            if receipt is None:
                raise RuntimeError("MISSING_LOCAL_REPORT_RECEIPT")
            return receipt
