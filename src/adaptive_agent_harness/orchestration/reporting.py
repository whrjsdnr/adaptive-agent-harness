"""Single-host periodic read-only SOC collection and central report management."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import RLock
from uuid import UUID

from pydantic import ValidationError

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.persistence import DeliveryReconciliation
from adaptive_agent_harness.contracts.reporting import (
    MAX_OBSERVATION_BYTES,
    RETRY_CODES,
    CentralReportSnapshot,
    DeliveryCode,
    ReportCollectionPolicy,
    ReportDeliveryReceipt,
    ReportEnvelope,
    ReportScheduleSnapshot,
    ReportSourceIdentity,
)
from adaptive_agent_harness.contracts.security_report import (
    AgentHealth,
    SecurityRisk,
    SOCObservation,
)
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.orchestration.security_reports import SOCRuntimeAdapter
from adaptive_agent_harness.porting.soc_runtime import SOCObservationSource, UnavailableSOCAdapter
from adaptive_agent_harness.runtime.report_transport import (
    LocalReportTransport,
    ReportClock,
    UTCReportClock,
)
from adaptive_agent_harness.storage.reporting import DeliveryReportSink, MemorySecurityReportStore


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("AWARE_COLLECTION_CLOCK_REQUIRED")
    return value.astimezone(UTC)


def _audit_failure(error: Exception) -> DeliveryCode:
    if isinstance(error, ValueError) and str(error) == "REPORT_AUDIT_CAPACITY":
        return DeliveryCode.CAPACITY
    return DeliveryCode.AUDIT_UNAVAILABLE


@dataclass
class _Source:
    identity: ReportSourceIdentity
    policy: ReportCollectionPolicy
    adapter: SOCRuntimeAdapter
    active_since: datetime | None = None
    last_host: str = "UNKNOWN"
    last_soc: str = "UNKNOWN"
    stale: bool = False
    missed: int = 0
    next_sequence: int = 1


class CentralReportCollector:
    """Declared local identities and existing SOC validation; never a security verdict engine."""

    def __init__(
        self,
        host: HostHarnessManager,
        clock: ReportClock | None = None,
        *,
        store: MemorySecurityReportStore | None = None,
        max_sources: int = 64,
        max_deliveries: int = 1024,
        max_age_seconds: int = 300,
    ) -> None:
        if type(max_sources) is not int or not 1 <= max_sources <= 256:
            raise ValueError("INVALID_SOURCE_CAPACITY")
        if type(max_deliveries) is not int or not 1 <= max_deliveries <= 8192:
            raise ValueError("INVALID_DELIVERY_CAPACITY")
        if type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 86400:
            raise ValueError("INVALID_REPORT_MAX_AGE")
        self.host, self.clock = host, clock if clock is not None else UTCReportClock()
        self.store = store if store is not None else MemorySecurityReportStore()
        self._max_sources, self._max_deliveries, self._max_age = (
            max_sources,
            max_deliveries,
            max_age_seconds,
        )
        self._sources: dict[UUID, _Source] = {}
        self._ledger: dict[tuple[UUID, int], tuple[str, ReportDeliveryReceipt]] = {}
        self._last_receipts: dict[UUID, ReportDeliveryReceipt] = {}
        self._envelope_ids: set[UUID] = set()
        self._last_clock: datetime | None = None
        self._lock = RLock()
        self._checkpoint = None
        self._persistence_guard = None

    def now(self) -> datetime:
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            now = _aware(self.clock.now())
            if self._last_clock is not None and now < self._last_clock:
                raise ValueError("COLLECTION_CLOCK_REVERSED")
            self._last_clock = now
            return now

    def register(
        self, identity: ReportSourceIdentity, policy: ReportCollectionPolicy | None = None
    ) -> None:
        identity = ReportSourceIdentity.model_validate_json(identity.model_dump_json())
        policy = ReportCollectionPolicy.model_validate_json(
            (policy or ReportCollectionPolicy()).model_dump_json()
        )
        with self._lock:
            now = self.now()
            if len(self._sources) >= self._max_sources:
                raise ValueError("REPORT_SOURCE_CAPACITY")
            if identity.source_id in self._sources or any(
                content_hash(s.identity.binding.model_dump(mode="json"))
                == content_hash(identity.binding.model_dump(mode="json"))
                for s in self._sources.values()
            ):
                raise ValueError("DUPLICATE_REPORT_SOURCE")
            adapter = SOCRuntimeAdapter(
                self.host,
                identity.binding,
                UnavailableSOCAdapter(),
                receiver=self.store.reports,
                max_age_seconds=self._max_age,
            )
            host_state = adapter.status(now=now).host_state
            self.store.append(
                now=now, source_id=identity.source_id, code="REGISTERED", host_after=host_state
            )
            self._sources[identity.source_id] = _Source(
                identity,
                policy,
                adapter,
                active_since=now if host_state == "RUNNING" else None,
                last_host=host_state,
            )

    def change_policy(self, source_id: UUID, policy: ReportCollectionPolicy) -> None:
        policy = ReportCollectionPolicy.model_validate_json(policy.model_dump_json())
        with self._lock:
            entry = self._sources[source_id]
            self.store.append(now=self.now(), source_id=source_id, code="PERIOD_CHANGED")
            entry.policy = policy  # Never clears an existing STALE episode.

    def verify_ack(self, envelope: ReportEnvelope, receipt: ReportDeliveryReceipt) -> bool:
        """Local ledger corroboration, not remote transport authentication."""
        with self._lock:
            old = self._ledger.get((envelope.source.source_id, envelope.sequence))
            return (
                old is not None
                and old[0] == envelope.digest
                and (old[1].report_id, old[1].report_received_at)
                == (receipt.report_id, receipt.report_received_at)
            )

    def record(self, source_id: UUID, code, *, envelope: ReportEnvelope | None = None) -> None:
        with self._lock:
            if source_id not in self._sources:
                raise KeyError(source_id)
            self.store.append(
                now=self.now(),
                source_id=source_id,
                code=code,
                stage="SCHEDULER",
                envelope_id=envelope.envelope_id if envelope else None,
                payload_sha256=envelope.payload_sha256 if envelope else None,
            )

    def snapshot(self, source_id: UUID, *, record_changes: bool = True) -> CentralReportSnapshot:
        with self._lock:
            now = self.now() if record_changes else _aware(self.clock.now())
            if self._last_clock is not None and now < self._last_clock:
                raise ValueError("COLLECTION_CLOCK_REVERSED")
            entry = self._sources[source_id]
            status = entry.adapter.status(now=now)
            if record_changes and status.host_state != entry.last_host:
                self.store.append(
                    now=now,
                    source_id=source_id,
                    code="HOST_CHANGED",
                    host_before=entry.last_host,
                    host_after=status.host_state,
                )
                entry.last_host = status.host_state
            if record_changes and status.soc_state != entry.last_soc:
                self.store.append(
                    now=now,
                    source_id=source_id,
                    code="SOC_CHANGED",
                    soc_before=entry.last_soc,
                    soc_after=status.soc_state,
                )
                entry.last_soc = status.soc_state
            latest = self.store.latest(source_id)
            stale, missed = entry.stale, entry.missed
            fresh = "STALE" if stale else "UNKNOWN"
            if status.host_state == "RUNNING":
                active_since = entry.active_since if entry.active_since is not None else now
                if record_changes and entry.active_since is None:
                    entry.active_since = now
                anchor = latest[1] if latest else active_since
                deadline = anchor + timedelta(
                    seconds=entry.policy.interval_seconds + entry.policy.grace_seconds
                )
                expired = (
                    now > deadline
                    or latest is not None
                    and now - latest[0].generated_at > timedelta(seconds=self._max_age)
                )
                if expired and not stale:
                    stale, missed = True, missed + 1
                    if record_changes:
                        self.store.append(
                            now=now,
                            source_id=source_id,
                            code="MISSED",
                            state_before="FRESH" if latest else "UNKNOWN",
                            state_after="STALE",
                        )
                        entry.stale, entry.missed = stale, missed
                fresh = "STALE" if stale else "FRESH" if latest else "UNKNOWN"
            reported_risk = latest[0].overall_risk if latest else SecurityRisk.UNKNOWN
            reported_health = latest[0].agent_health if latest else AgentHealth.UNKNOWN
            usable = fresh == "FRESH" and status.soc_state == "RUNNING"
            current_health = reported_health if usable else AgentHealth.UNKNOWN
            if status.host_state == "RUNNING" and status.soc_state in ("FAILED", "EXITED"):
                current_health = status.agent_health
            return CentralReportSnapshot(
                source=entry.identity,
                host_state=status.host_state,
                soc_state=status.soc_state,
                execution_state=status.execution_state,
                freshness=fresh,
                latest_report_id=latest[0].report_id if latest else None,
                last_success_at=latest[1] if latest else None,
                reported_risk=reported_risk,
                reported_health=reported_health,
                current_risk=reported_risk if usable else "UNKNOWN",
                current_health=current_health,
                missed_episodes=missed,
            )

    def aggregate(self) -> dict[str, dict[str, int]]:
        with self._lock:
            snapshots = [self.snapshot(key) for key in self._sources]
            # Counts of reported advisory states, not a new threat severity or action decision.
            return {
                "risk_counts": {
                    value.value: sum(s.current_risk == value for s in snapshots)
                    for value in SecurityRisk
                },
                "health_counts": {
                    value.value: sum(s.current_health == value for s in snapshots)
                    for value in AgentHealth
                },
                "freshness_counts": {
                    value: sum(s.freshness == value for s in snapshots)
                    for value in ("UNKNOWN", "FRESH", "STALE")
                },
            }

    def _nack(
        self, envelope: ReportEnvelope, code: DeliveryCode, now: datetime
    ) -> ReportDeliveryReceipt:
        try:
            self.store.append(
                now=now,
                source_id=envelope.source.source_id,
                code=code,
                envelope_id=envelope.envelope_id,
                payload_sha256=envelope.payload_sha256,
            )
        except Exception as error:
            code = _audit_failure(error)  # No silent ACK or invented capacity diagnosis.
        return self._receipt(
            ReportDeliveryReceipt(
                envelope_id=envelope.envelope_id,
                source_id=envelope.source.source_id,
                sequence=envelope.sequence,
                payload_sha256=envelope.payload_sha256,
                received_at=now,
                status="NACK",
                code=code,
            )
        )

    def _receipt(self, receipt: ReportDeliveryReceipt) -> ReportDeliveryReceipt:
        # Bounded by registered sources. Unknown identities cannot expand a registry.
        if receipt.source_id in self._sources:
            self._last_receipts[receipt.source_id] = receipt
        return receipt

    def receive(self, envelope: ReportEnvelope) -> ReportDeliveryReceipt:
        with self._lock:
            now = self.now()
            if not isinstance(envelope, ReportEnvelope):
                raise ValueError("INVALID_REPORT_ENVELOPE")
            if (
                not isinstance(envelope.payload_json, str)
                or len(envelope.payload_json) > MAX_OBSERVATION_BYTES
            ):
                return self._nack(envelope, DeliveryCode.INVALID_ENVELOPE, now)
            try:
                checked = ReportEnvelope.model_validate_json(envelope.model_dump_json())
            except (ValueError, UnicodeError):
                try:
                    actual = hashlib.sha256(envelope.payload_json.encode()).hexdigest()
                except UnicodeError:
                    return self._nack(envelope, DeliveryCode.INVALID_ENVELOPE, now)
                code = (
                    DeliveryCode.PAYLOAD_TAMPERED
                    if actual != envelope.payload_sha256
                    else DeliveryCode.INVALID_ENVELOPE
                )
                return self._nack(envelope, code, now)
            envelope = checked
            key = (envelope.source.source_id, envelope.sequence)
            entry = self._sources.get(envelope.source.source_id)
            if entry is None:
                return self._nack(envelope, DeliveryCode.SOURCE_UNKNOWN, now)
            if envelope.source.fingerprint != entry.identity.fingerprint:
                return self._nack(envelope, DeliveryCode.IDENTITY_MISMATCH, now)
            if entry.adapter.status(now=now).host_state != "RUNNING":
                return self._nack(envelope, DeliveryCode.HOST_NOT_RUNNING, now)
            old = self._ledger.get(key)
            if old is not None:
                if old[0] != envelope.digest:
                    return self._nack(envelope, DeliveryCode.SEQUENCE_CONFLICT, now)
                try:
                    self.store.append(
                        now=now,
                        source_id=envelope.source.source_id,
                        code=DeliveryCode.DELIVERY_DUPLICATE,
                        envelope_id=envelope.envelope_id,
                        payload_sha256=envelope.payload_sha256,
                        report_id=old[1].report_id,
                    )
                except Exception as error:
                    return self._nack(envelope, _audit_failure(error), now)
                return self._receipt(
                    old[1].model_copy(
                        update={
                            "created_at": now,
                            "received_at": now,
                            "code": DeliveryCode.DELIVERY_DUPLICATE,
                        }
                    )
                )
            if envelope.envelope_id in self._envelope_ids:
                return self._nack(envelope, DeliveryCode.ENVELOPE_ID_REPLAY, now)
            if envelope.sequence != entry.next_sequence:
                return self._nack(envelope, DeliveryCode.SEQUENCE_GAP, now)
            if len(self._ledger) >= self._max_deliveries:
                return self._nack(envelope, DeliveryCode.CAPACITY, now)
            if not timedelta(0) <= now - envelope.sent_at <= timedelta(seconds=self._max_age):
                return self._nack(envelope, DeliveryCode.STALE, now)
            try:
                self.store.require_audit_capacity()
                observation = SOCObservation.model_validate_json(envelope.payload_json)
                sink = DeliveryReportSink(self.store, envelope, observation.report.report_id, now)
                result = entry.adapter.receive_observation(observation, now=now, receipt_sink=sink)
            except ValidationError:
                return self._nack(envelope, DeliveryCode.REPORT_INVALID, now)
            except ValueError as error:
                codes = {
                    "REPORT_STALE_OR_FUTURE": DeliveryCode.STALE,
                    "REPORT_OUT_OF_ORDER": DeliveryCode.REPORT_OUT_OF_ORDER,
                    "REPORT_IDENTITY_MISMATCH": DeliveryCode.IDENTITY_MISMATCH,
                    "REPORT_ID_CONFLICT": DeliveryCode.REPORT_ID_CONFLICT,
                    "REPORT_AUDIT_CAPACITY": DeliveryCode.CAPACITY,
                    "REPORT_CAPACITY_REQUIRES_EXPLICIT_ARCHIVAL": DeliveryCode.CAPACITY,
                }
                return self._nack(envelope, codes.get(str(error), DeliveryCode.REPORT_INVALID), now)
            except Exception:
                return self._nack(envelope, DeliveryCode.UNAVAILABLE, now)
            if result.receipt is None:
                return self._nack(
                    envelope,
                    DeliveryCode.HOST_NOT_RUNNING
                    if result.host_state != "RUNNING"
                    else DeliveryCode.SOC_NOT_RUNNING,
                    now,
                )
            accepted_at = self.store.accepted_at(result.report_id)
            receipt = ReportDeliveryReceipt(
                envelope_id=envelope.envelope_id,
                source_id=envelope.source.source_id,
                sequence=envelope.sequence,
                payload_sha256=envelope.payload_sha256,
                received_at=now,
                status="ACK",
                code="ACCEPTED" if result.receipt == "ACCEPTED" else "REPORT_DUPLICATE",
                report_id=result.report_id,
                report_received_at=accepted_at,
            )
            self._ledger[key] = (envelope.digest, receipt)
            self._receipt(receipt)
            self._envelope_ids.add(envelope.envelope_id)
            entry.next_sequence += 1
            if result.receipt == "ACCEPTED":
                entry.stale = False
            # A persistence failure must propagate rather than returning an ACK.
            if self._checkpoint is not None:
                self._checkpoint("BEFORE_ACK")
            return receipt


@dataclass
class _Schedule:
    identity: ReportSourceIdentity
    provider: SOCObservationSource
    policy: ReportCollectionPolicy
    next_report: datetime | None
    state: str = "WAITING"
    requested_at: datetime | None = None
    attempted_at: datetime | None = None
    success_at: datetime | None = None
    retry_at: datetime | None = None
    attempts: int = 0
    sequence: int = 1
    pending: ReportEnvelope | None = None
    error: DeliveryCode | None = None


class PeriodicReportScheduler:
    """Explicit tick, virtual-clock friendly, at most one attempt per source per tick."""

    def __init__(self, collector: CentralReportCollector, transport: LocalReportTransport):
        self.collector, self.transport = collector, transport
        self._entries: dict[UUID, _Schedule] = {}
        self._lock = RLock()
        self._checkpoint = None
        self._persistence_guard = None

    def register(
        self,
        identity: ReportSourceIdentity,
        provider: SOCObservationSource,
        *,
        policy: ReportCollectionPolicy | None = None,
    ) -> None:
        with self._lock:
            policy = ReportCollectionPolicy.model_validate_json(
                (policy or ReportCollectionPolicy()).model_dump_json()
            )
            identity = ReportSourceIdentity.model_validate_json(identity.model_dump_json())
            now = self.collector.now()
            self.collector.register(identity, policy)
            self._entries[identity.source_id] = _Schedule(
                identity, provider, policy, now + timedelta(seconds=policy.interval_seconds)
            )
            self.collector.snapshot(
                identity.source_id
            )  # Establish active monitoring, without querying SOC.

    def change_period(self, source_id: UUID, interval_seconds: int) -> None:
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            entry = self._entries[source_id]
            policy = ReportCollectionPolicy.model_validate(
                {**entry.policy.model_dump(), "interval_seconds": interval_seconds}
            )
            self.collector.change_policy(source_id, policy)
            entry.policy = policy
            if entry.next_report is not None:
                entry.next_report = self.collector.now() + timedelta(seconds=interval_seconds)
            # In-flight envelope/retry budget is retained unchanged.

    def snapshot(self, source_id: UUID) -> ReportScheduleSnapshot:
        with self._lock:
            e = self._entries[source_id]
            return ReportScheduleSnapshot(
                source=e.identity,
                policy=e.policy,
                state=e.state,
                requested_at=e.requested_at,
                last_attempt_at=e.attempted_at,
                last_success_at=e.success_at,
                next_report_at=e.next_report,
                retry_at=e.retry_at,
                attempts=e.attempts,
                next_sequence=e.sequence,
                pending_envelope_id=e.pending.envelope_id if e.pending else None,
                last_error=e.error,
            )

    def _fail(
        self, entry: _Schedule, code: DeliveryCode, now: datetime, *, uncertain: bool
    ) -> None:
        entry.error = code
        try:
            self.collector.record(entry.identity.source_id, code, envelope=entry.pending)
        except Exception as error:
            entry.error = _audit_failure(error)
        if entry.error in RETRY_CODES and entry.attempts <= entry.policy.max_retries:
            entry.retry_at = now + timedelta(seconds=entry.policy.retry_seconds)
            entry.state = "RETRYING"
            return
        entry.retry_at = None
        if uncertain and entry.pending is not None:
            entry.state, entry.next_report = "DELIVERY_UNKNOWN", None
        else:
            entry.state, entry.pending = "FAILED", None
            if entry.error in (DeliveryCode.CAPACITY, DeliveryCode.AUDIT_UNAVAILABLE):
                entry.next_report = None
            elif entry.next_report is not None and entry.next_report <= now:
                entry.next_report = now + timedelta(seconds=entry.policy.interval_seconds)

    def tick(self) -> tuple[ReportScheduleSnapshot, ...]:
        with self._lock:
            now = self.collector.now()
            for source_id, e in self._entries.items():
                try:
                    view = self.collector.snapshot(source_id)
                except Exception as error:
                    if e.pending is not None:
                        e.state = "DELIVERY_UNKNOWN"
                    elif e.state != "DELIVERY_UNKNOWN":
                        e.state = "FAILED"
                    e.error = _audit_failure(error)
                    e.next_report, e.retry_at = None, None
                    continue
                if e.state == "DELIVERY_UNKNOWN":
                    continue
                if view.host_state != "RUNNING" or view.soc_state in (
                    "STOPPING",
                    "EXITED",
                    "FAILED",
                ):
                    e.state = (
                        "HOST_UNKNOWN"
                        if view.host_state == "UNKNOWN"
                        else "STOPPED"
                        if view.host_state in ("COMPLETED", "FAILED", "CANCELLED")
                        or view.soc_state in ("STOPPING", "EXITED", "FAILED")
                        else "PAUSED"
                    )
                    if e.state == "STOPPED":
                        if e.pending is not None:
                            e.state = "DELIVERY_UNKNOWN"
                        e.next_report, e.retry_at = None, None
                    continue
                if e.state in ("DELIVERY_UNKNOWN", "STOPPED"):
                    continue
                if e.state in ("PAUSED", "HOST_UNKNOWN"):
                    e.state = "RETRYING" if e.retry_at is not None else "WAITING"
                due = e.retry_at if e.retry_at is not None else e.next_report
                if due is None or now < due:
                    continue
                if e.retry_at is None:
                    e.attempts, e.requested_at = 0, now
                    e.next_report = now + timedelta(seconds=e.policy.interval_seconds)
                e.attempts += 1
                e.attempted_at = now
                e.retry_at = None
                try:
                    self.collector.record(source_id, "REQUESTED", envelope=e.pending)
                except Exception as error:
                    # An existing outbox may already have reached the receiver with
                    # its ACK lost. Audit failure proves nothing about that delivery.
                    self._fail(e, _audit_failure(error), now, uncertain=e.pending is not None)
                    continue
                try:
                    if e.pending is None:
                        observation = e.provider.observe()
                        if not isinstance(observation, SOCObservation):
                            raise ValueError("INVALID_SOC_OBSERVATION")
                        observation = SOCObservation.model_validate_json(
                            observation.model_dump_json()
                        )
                        raw = observation.model_dump_json()
                        e.pending = ReportEnvelope(
                            source=e.identity,
                            sequence=e.sequence,
                            sent_at=now,
                            payload_sha256=hashlib.sha256(raw.encode()).hexdigest(),
                            payload_json=raw,
                        )
                except (ValidationError, ValueError, UnicodeError):
                    self._fail(e, DeliveryCode.REPORT_INVALID, now, uncertain=False)
                    continue
                except Exception:
                    self._fail(e, DeliveryCode.UNAVAILABLE, now, uncertain=False)
                    continue
                if self._checkpoint is not None:
                    self._checkpoint("OUTBOX")
                try:
                    receipt = self.transport.send(e.pending)
                    receipt = ReportDeliveryReceipt.model_validate_json(receipt.model_dump_json())
                    if (
                        receipt.envelope_id,
                        receipt.source_id,
                        receipt.sequence,
                        receipt.payload_sha256,
                    ) != (
                        e.pending.envelope_id,
                        source_id,
                        e.pending.sequence,
                        e.pending.payload_sha256,
                    ) or not e.pending.sent_at <= receipt.received_at <= now:
                        raise ValueError("DELIVERY_RECEIPT_MISMATCH")
                    if receipt.status == "ACK" and not self.collector.verify_ack(
                        e.pending, receipt
                    ):
                        raise ValueError("ACK_NOT_CORROBORATED_BY_LOCAL_COLLECTOR")
                except Exception as error:
                    # Persistence failures are not transport timeouts. The enclosing
                    # durable session must roll back/recover and fail closed.
                    from adaptive_agent_harness.storage.harness_state import HarnessStateError

                    if isinstance(error, HarnessStateError):
                        raise
                    self._fail(e, DeliveryCode.TRANSPORT_FAILURE, now, uncertain=True)
                    continue
                if receipt.status == "ACK":
                    e.sequence += 1
                    e.success_at = receipt.report_received_at
                    e.state, e.pending, e.error = "ACTIVE", None, None
                    if e.next_report is not None and e.next_report <= now:
                        e.next_report = now + timedelta(seconds=e.policy.interval_seconds)
                else:
                    self._fail(e, receipt.code, now, uncertain=receipt.code in RETRY_CODES)
            return tuple(self.snapshot(source_id) for source_id in self._entries)

    def reconcile_delivery(
        self, source_id: UUID, *, expected_envelope_sha256: str
    ) -> DeliveryReconciliation:
        """Shared explicit ACK reconciliation; absence never proves delivery."""

        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            schedule = self._entries[source_id]
            pending = schedule.pending
            if pending is None or pending.digest != expected_envelope_sha256:
                raise ValueError("RECONCILIATION_BINDING_MISMATCH")
            if schedule.state != "DELIVERY_UNKNOWN":
                raise ValueError("RECONCILIATION_REQUIRES_DELIVERY_UNKNOWN")
            old = self.collector._ledger.get((source_id, pending.sequence))
            status, receipt = "DELIVERY_UNKNOWN", None
            if old is not None:
                status = "ACK_RECORDED" if old[0] == pending.digest else "CONFLICT"
                if status == "ACK_RECORDED":
                    receipt = old[1]
            self.collector.record(
                source_id,
                {
                    "ACK_RECORDED": "RECONCILED_ACK",
                    "CONFLICT": "RECONCILIATION_CONFLICT",
                    "DELIVERY_UNKNOWN": "RECONCILIATION_UNKNOWN",
                }[status],
                envelope=pending,
            )
            if receipt is not None:
                schedule.sequence += 1
                schedule.success_at = receipt.report_received_at
                schedule.pending, schedule.error = None, None
                # Reconciliation neither restarts a Run nor schedules a fresh report.
                schedule.state = (
                    "HOST_UNKNOWN"
                    if self.collector.snapshot(source_id).host_state == "UNKNOWN"
                    else "PAUSED"
                )
                schedule.next_report, schedule.retry_at = None, None
            if self._checkpoint is not None:
                self._checkpoint("RECONCILE")
            return DeliveryReconciliation(
                source_id=source_id,
                envelope_sha256=pending.digest,
                status=status,
                reconciled_at=self.collector.clock.now(),
                receipt=receipt,
                execution_evidence=schedule.identity.transport_evidence,
            )

    def resume_source(
        self, source_id: UUID, provider: SOCObservationSource, *, expected_source_sha256: str
    ) -> None:
        """Trusted explicit provider binding. No source poll, ACK or process start."""
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            entry = self._entries[source_id]
            if (
                entry.identity.fingerprint != expected_source_sha256
                or getattr(provider, "read_only", False) is not True
            ):
                raise ValueError("REPORT_PROVIDER_BINDING_MISMATCH")
            if entry.pending is not None or entry.state == "DELIVERY_UNKNOWN":
                raise ValueError("DELIVERY_RECONCILIATION_REQUIRED")
            if self.collector.snapshot(source_id).host_state != "RUNNING":
                raise ValueError("CONFIRMED_RUNTIME_REQUIRED")
            entry.provider = provider
            entry.state, entry.error, entry.retry_at, entry.attempts = "WAITING", None, None, 0
            entry.next_report = self.collector.now() + timedelta(
                seconds=entry.policy.interval_seconds
            )
