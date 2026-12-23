"""Bounded local SOC report receiver and read-only Host Manager integration."""

from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Literal, Protocol
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.security_report import (
    MAX_REPORT_BYTES,
    AgentHealth,
    SecurityReport,
    SOCBinding,
    SOCObservation,
)
from adaptive_agent_harness.orchestration.environments import (
    HostHarnessManager,
    HostRequestObservation,
)
from adaptive_agent_harness.porting.soc_runtime import (
    SOCObservationSource,
    SOCObservationUnavailable,
)


class ReportReceiptSink(Protocol):
    def receive(
        self, payload: bytes, *, expected: SOCBinding
    ) -> Literal["ACCEPTED", "DUPLICATE"]: ...

    def get(self, report_id: UUID, *, expected: SOCBinding) -> SecurityReport: ...

    def __len__(self) -> int: ...


class SecurityReportReceiver:
    """Single-process, bounded ID ledger. Not a durable or authenticated transport."""

    def __init__(self, *, max_reports: int = 128) -> None:
        if type(max_reports) is not int or not 1 <= max_reports <= 4096:
            raise ValueError("INVALID_REPORT_CAPACITY")
        self._max_reports = max_reports
        self._reports: dict[UUID, SecurityReport] = {}
        self._lock = RLock()
        self._persistence_guard = None

    @contextmanager
    def transaction(self):
        """Bounded in-memory rollback for report-plus-audit publication; no durability claim."""
        with self._lock:
            before = self._reports.copy()
            try:
                yield self
            except BaseException:
                self._reports = before
                raise

    def receive(self, payload: bytes, *, expected: SOCBinding) -> Literal["ACCEPTED", "DUPLICATE"]:
        if self._persistence_guard is not None:
            self._persistence_guard()
        if not isinstance(payload, bytes) or len(payload) > MAX_REPORT_BYTES:
            raise ValueError("REPORT_SIZE_LIMIT")
        report = SecurityReport.model_validate_json(payload)
        expected = SOCBinding.model_validate_json(expected.model_dump_json())
        if content_hash(report.binding.model_dump(mode="json")) != content_hash(
            expected.model_dump(mode="json")
        ):
            raise ValueError("REPORT_IDENTITY_MISMATCH")
        with self._lock:
            old = self._reports.get(report.report_id)
            if old is not None:
                if old.digest != report.digest:
                    raise ValueError("REPORT_ID_CONFLICT")
                return "DUPLICATE"
            if len(self._reports) >= self._max_reports:
                raise ValueError("REPORT_CAPACITY_REQUIRES_EXPLICIT_ARCHIVAL")
            self._reports[report.report_id] = report
            return "ACCEPTED"

    def get(self, report_id: UUID, *, expected: SOCBinding) -> SecurityReport:
        with self._lock:
            report = self._reports[report_id]
            if content_hash(report.binding.model_dump(mode="json")) != content_hash(
                expected.model_dump(mode="json")
            ):
                raise ValueError("REPORT_IDENTITY_MISMATCH")
            return report

    def __len__(self) -> int:
        with self._lock:
            return len(self._reports)


@dataclass(frozen=True)
class SOCRuntimeStatus:
    host_state: str
    soc_state: str = "UNKNOWN"
    agent_health: AgentHealth = AgentHealth.UNKNOWN
    execution_evidence: str = "UNVERIFIED"
    error_code: str | None = None
    report_id: UUID | None = None
    receipt: Literal["ACCEPTED", "DUPLICATE"] | None = None

    @property
    def execution_state(self) -> str:
        """Never turn an unconfirmed SOC exit into confirmed host completion."""
        if self.host_state == "RUNNING" and self.soc_state != "RUNNING":
            return "UNKNOWN"
        return self.host_state


def _host_state(view: HostRequestObservation) -> str:
    queue, runtime = view.queue, view.runtime
    # An unsuccessful stop must remain UNKNOWN even when cancellation is pending.
    if runtime is not None and runtime.state == "UNKNOWN":
        return "UNKNOWN"
    if view.stop_in_progress or queue.cancel_requested and queue.reservation_held:
        return "STOPPING"
    if queue.state != "RUNNING":
        return queue.state.value
    if runtime is None or runtime.state != "RUNNING" or not queue.reservation_held:
        return "UNKNOWN"
    return "RUNNING"


class SOCRuntimeAdapter:
    """Poll only an explicitly injected read-only source. No execution authority.

    A final atomic Host observation is the admission point. Later cancellation
    does not revoke a report already admitted; prior/in-flight cancellation blocks
    it. Host reservations are never mutated by reporting, including EXITED/FAILED.
    """

    def __init__(
        self,
        host: HostHarnessManager,
        binding: SOCBinding,
        source: SOCObservationSource,
        *,
        receiver: ReportReceiptSink | None = None,
        max_age_seconds: int = 300,
    ) -> None:
        self._host = host
        self.binding = SOCBinding.model_validate_json(binding.model_dump_json())
        self._source = source
        self.receiver = receiver if receiver is not None else SecurityReportReceiver()
        if type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 86400:
            raise ValueError("INVALID_REPORT_MAX_AGE")
        self._max_age = timedelta(seconds=max_age_seconds)
        self._latest: SOCObservation | None = None
        self._observed_at: datetime | None = None
        self._last_generated: datetime | None = None
        self._terminal = False
        self._lock = RLock()
        self._view()  # Fail closed on an unknown request or mismatched run/harness.

    def _view(self) -> HostRequestObservation:
        view = self._host.observe_request(self.binding.request_id)
        if (view.queue.request.run_id, view.queue.request.harness_id) != (
            self.binding.run_id,
            self.binding.harness_id,
        ):
            raise ValueError("SOC_HOST_BINDING_MISMATCH")
        return view

    def status(self, *, now: datetime | None = None) -> SOCRuntimeStatus:
        now = self._time(now)
        with self._lock:
            state = _host_state(self._view())
            observed = self._latest
            fresh = (
                self._observed_at is not None
                and timedelta(0) <= now - self._observed_at <= self._max_age
            )
            return SOCRuntimeStatus(
                host_state=state,
                soc_state=observed.runtime_state if observed and fresh else "UNKNOWN",
                agent_health=observed.report.agent_health
                if observed and fresh
                else AgentHealth.UNKNOWN,
                execution_evidence=self.binding.execution_evidence,
            )

    def health_check(self, *, now: datetime | None = None) -> AgentHealth:
        # Cached reported health only; no invented SOC health endpoint or liveness inference.
        view = self.status(now=now)
        return (
            view.agent_health
            if view.host_state == view.soc_state == "RUNNING"
            else AgentHealth.UNKNOWN
        )

    @staticmethod
    def _time(now: datetime | None) -> datetime:
        value = now if now is not None else datetime.now(UTC)
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("AWARE_REPORT_CLOCK_REQUIRED")
        return value.astimezone(UTC)

    def poll(self, *, now: datetime | None = None) -> SOCRuntimeStatus:
        now = self._time(now)
        with self._lock:
            state = _host_state(self._view())
            if state != "RUNNING" or self._terminal:
                return SOCRuntimeStatus(state, error_code="HOST_OR_SOC_NOT_REPORTABLE")
            try:
                observation = self._source.observe()
            except SOCObservationUnavailable:
                self._latest, self._observed_at = None, None
                return SOCRuntimeStatus(state, error_code="SOC_REPORT_UNAVAILABLE")
            result = self.receive_observation(observation, now=now)
            if result.error_code == "HOST_OR_SOC_NOT_REPORTABLE":
                return replace(result, error_code="HOST_CHANGED_DURING_REPORT")
            return result

    def receive_observation(
        self,
        observation: SOCObservation,
        *,
        now: datetime | None = None,
        receipt_sink: ReportReceiptSink | None = None,
    ) -> SOCRuntimeStatus:
        """Reuse the same admission checks for a locally delivered observation."""
        now = self._time(now)
        sink = receipt_sink if receipt_sink is not None else self.receiver
        with self._lock:
            state = _host_state(self._view())
            if state != "RUNNING" or self._terminal:
                return SOCRuntimeStatus(state, error_code="HOST_OR_SOC_NOT_REPORTABLE")
            if not isinstance(observation, SOCObservation):
                raise ValueError("INVALID_SOC_OBSERVATION")
            # Revalidate injected instances as well as JSON to reject model_copy bypasses.
            raw = observation.model_dump_json().encode("utf-8")
            if len(raw) > MAX_REPORT_BYTES + 1024:
                raise ValueError("OBSERVATION_SIZE_LIMIT")
            observation = SOCObservation.model_validate_json(raw)
            report = observation.report
            if content_hash(report.binding.model_dump(mode="json")) != content_hash(
                self.binding.model_dump(mode="json")
            ):
                raise ValueError("REPORT_IDENTITY_MISMATCH")
            if not timedelta(0) <= now - report.generated_at <= self._max_age:
                raise ValueError("REPORT_STALE_OR_FUTURE")
            if self._last_generated is not None and report.generated_at < self._last_generated:
                raise ValueError("REPORT_OUT_OF_ORDER")
            # Recheck after the injected call; it may overlap stop/cancel/finish.
            state = _host_state(self._view())
            if state != "RUNNING":
                return SOCRuntimeStatus(state, error_code="HOST_CHANGED_DURING_REPORT")
            if self._terminal:
                return SOCRuntimeStatus(state, error_code="SOC_TERMINATION_REQUIRES_HOST_OBSERVER")
            if observation.runtime_state in ("STOPPING", "EXITED", "FAILED"):
                self._latest, self._observed_at = observation, report.generated_at
                self._last_generated = report.generated_at
                self._terminal = True
                return SOCRuntimeStatus(
                    state,
                    observation.runtime_state,
                    report.agent_health,
                    self.binding.execution_evidence,
                    "SOC_TERMINATION_REQUIRES_HOST_OBSERVER",
                )
            if observation.runtime_state != "RUNNING":
                self._latest, self._observed_at = observation, report.generated_at
                self._last_generated = report.generated_at
                return SOCRuntimeStatus(
                    state,
                    execution_evidence=self.binding.execution_evidence,
                    error_code="SOC_RUNTIME_UNKNOWN",
                )
            receipt = sink.receive(report.model_dump_json().encode(), expected=self.binding)
            self._latest, self._observed_at = observation, report.generated_at
            self._last_generated = report.generated_at
            return SOCRuntimeStatus(
                state,
                observation.runtime_state,
                report.agent_health,
                self.binding.execution_evidence,
                report_id=report.report_id,
                receipt=receipt,
            )
