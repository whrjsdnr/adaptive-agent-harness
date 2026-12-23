"""Single-host central views/registry over the existing durable Mock workflow.

FIFO, reporting, reservations, termination and SQLite transactions stay in their
existing engines. No HTTP service, new scheduler or security decision engine.
"""

from threading import RLock
from typing import Any, Literal, Self
from uuid import UUID

from adaptive_agent_harness.contracts.management import (
    HarnessRegistration,
    HarnessRegistryState,
    ManagedHarnessSnapshot,
    ManagedHostSnapshot,
)
from adaptive_agent_harness.contracts.mock_workflow import (
    MockWorkflowRequest,
    MockWorkflowReview,
    fingerprint,
)
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.reporting import ReportAuditEvent
from adaptive_agent_harness.contracts.security_report import AgentHealth, SecurityRisk
from adaptive_agent_harness.orchestration.recovery import PersistentMockWorkflow, _atomic
from adaptive_agent_harness.orchestration.state_codec import restore
from adaptive_agent_harness.storage.harness_state import HarnessStateError, SQLiteHarnessStateStore


class CentralHarnessManager(PersistentMockWorkflow):
    """One declared host identity, bounded registry, existing FIFO and local report ledger."""

    @staticmethod
    def execution_platform(state_store, configuration, **kwargs):
        """Explicit real-payload facade; legacy Mock sessions are never relabelled."""
        from .platform import IntegratedHarnessPlatform

        return IntegratedHarnessPlatform(state_store, configuration, **kwargs)

    @staticmethod
    def inspect_execution_read_only(state_store):
        from adaptive_agent_harness.contracts.integration import IntegratedPlatformState

        from .platform_view import IntegratedManagementView

        if not state_store.read_only:
            raise HarnessStateError("STATE_DB_READ_ONLY_REQUIRED")
        state = state_store.load()
        if not isinstance(state, IntegratedPlatformState):
            raise HarnessStateError("REAL_PLATFORM_CHECKPOINT_REQUIRED")
        return IntegratedManagementView(state)

    _supports_registry = True

    def __init__(
        self,
        state_store: SQLiteHarnessStateStore,
        *,
        host_id: UUID,
        max_harnesses: int = 32,
        max_concurrent: int = 1,
        **kwargs: Any,
    ) -> None:
        self._central_registry = HarnessRegistryState(host_id=host_id, max_harnesses=max_harnesses)
        super().__init__(state_store, max_concurrent=max_concurrent, **kwargs)

    @classmethod
    def resume(cls, state_store: SQLiteHarnessStateStore) -> Self:
        state = state_store.load()
        if state is not None and state.management is None:
            raise HarnessStateError("CENTRAL_REGISTRY_MISSING_NO_IMPLICIT_UPGRADE")
        return super().resume(state_store)

    @classmethod
    def inspect_read_only(cls, state_store: SQLiteHarnessStateStore) -> Self:
        """Recorded-state query facade only; never resume a session or invoke handles."""
        if not state_store.read_only:
            raise HarnessStateError("READ_ONLY_STORE_REQUIRED")
        state = state_store.load()
        if state is None or state.management is None:
            raise HarnessStateError("CENTRAL_REGISTRY_MISSING_NO_IMPLICIT_UPGRADE")
        instance = cls.__new__(cls)
        instance._session_lock = RLock()
        instance._depth, instance._owner = 0, None
        instance._failed, instance._store, instance._read_only_view = False, state_store, True
        instance._adopt(restore(state, recovered=False))
        return instance

    def _registration(self, harness_id: UUID) -> HarnessRegistration:
        for entry in self._central_registry.registrations:
            if entry.harness_id == harness_id:
                return entry
        raise ValueError("HARNESS_NOT_REGISTERED")

    def _check_host(self, host_id: UUID | None) -> None:
        if host_id is not None and host_id != self._central_registry.host_id:
            raise ValueError("UNKNOWN_MANAGED_HOST")

    @_atomic
    def register_harness(
        self, *, harness_id: UUID, agent_id: UUID, resource_budget: ResourceLimits
    ) -> HarnessRegistration:
        if any(r.harness_id == harness_id for r in self._central_registry.registrations):
            raise ValueError("DUPLICATE_HARNESS_REGISTRATION")
        entry = HarnessRegistration(
            harness_id=harness_id,
            agent_id=agent_id,
            host_id=self._central_registry.host_id,
            resource_budget=resource_budget,
            registered_at=self.clock.now(),
        )
        if any(
            getattr(entry.resource_budget, field) > getattr(self.host.capacity, field)
            for field in ("cpu_cores", "ram_bytes")
        ):
            raise ValueError("REGISTRY_BUDGET_EXCEEDS_HOST")
        registry = HarnessRegistryState.model_validate(
            {
                **self._central_registry.model_dump(),
                "registrations": (*self._central_registry.registrations, entry),
            }
        )
        self.collector.store.append(
            now=self.clock.now(),
            source_id=None,
            code="HARNESS_REGISTERED",
            harness_id=entry.harness_id,
            agent_id=entry.agent_id,
            host_id=entry.host_id,
            registration_sha256=fingerprint(entry),
        )
        self._central_registry = registry
        return entry

    @_atomic
    def submit(self, request: MockWorkflowRequest, review: MockWorkflowReview) -> UUID:
        request = MockWorkflowRequest.model_validate_json(request.model_dump_json())
        context = request.plan.context
        registration = self._registration(context.harness_id)
        if context.agent_id != registration.agent_id:
            raise ValueError("HARNESS_AGENT_BINDING_MISMATCH")
        if any(
            getattr(request.limits, field) > getattr(registration.resource_budget, field)
            for field in ("cpu_cores", "ram_bytes")
        ):
            raise ValueError("HARNESS_RESOURCE_BUDGET_EXCEEDED")
        for entry in self._entries.values():
            previous = entry.request.plan.context
            if previous.harness_id == context.harness_id and self.host.status(
                previous.request_id
            ).state in ("QUEUED", "RESERVED", "STARTING", "RUNNING"):
                raise ValueError("HARNESS_ALREADY_ACTIVE")
        return super().submit(request, review)

    def _harness_status(self, harness_id: UUID) -> ManagedHarnessSnapshot:
        registration = self._registration(harness_id)
        workflows = [
            (key, entry)
            for key, entry in self._entries.items()
            if entry.request.plan.context.harness_id == harness_id
        ]
        current = self.snapshot(workflows[-1][0]) if workflows else None
        reporting = current.reporting if current else None
        resources = self.host.resource_snapshot()
        runs = {entry.request.plan.context.run_id for _, entry in workflows}
        latest = None
        for _, entry in workflows:
            received = self.collector.store.latest(entry.identity.source_id)
            if received and (latest is None or received[1] >= latest[1]):
                latest = received  # Ties prefer the later explicitly submitted Run.
        report, received_at = latest if latest else (None, None)
        return ManagedHarnessSnapshot(
            registration=registration,
            observed_at=self.clock.now(),
            workflow_ids=tuple(key for key, _ in workflows),
            current_workflow=current,
            execution_status=current.execution_status if current else "UNKNOWN",
            reservations={
                run: limits for run, limits in resources.reservations.items() if run in runs
            },
            latest_security_report=report,
            last_report_at=received_at,
            latest_report_is_current_run=bool(
                report and current and report.binding.run_id == current.context.run_id
            ),
            current_risk=reporting.current_risk if reporting else "UNKNOWN",
            current_health=reporting.current_health if reporting else "UNKNOWN",
            report_freshness=reporting.freshness if reporting else "UNKNOWN",
            missed_episodes=reporting.missed_episodes if reporting else 0,
        )

    @_atomic
    def harness_status(self, harness_id: UUID) -> ManagedHarnessSnapshot:
        return self._harness_status(harness_id)

    @_atomic
    def list_harnesses(self, *, host_id: UUID | None = None) -> tuple[ManagedHarnessSnapshot, ...]:
        self._check_host(host_id)
        return tuple(
            self._harness_status(entry.harness_id) for entry in self._central_registry.registrations
        )

    @_atomic
    def unknown_harnesses(
        self, *, axis: Literal["EXECUTION", "SECURITY", "ANY"] = "EXECUTION"
    ) -> tuple[ManagedHarnessSnapshot, ...]:
        if axis not in ("EXECUTION", "SECURITY", "ANY"):
            raise ValueError("INVALID_UNKNOWN_AXIS")
        return tuple(
            row
            for row in self.list_harnesses()
            if axis in ("EXECUTION", "ANY")
            and row.execution_status == "UNKNOWN"
            or axis in ("SECURITY", "ANY")
            and row.current_risk == "UNKNOWN"
        )

    @_atomic
    def host_status(self, host_id: UUID) -> ManagedHostSnapshot:
        self._check_host(host_id)
        rows = self.list_harnesses()
        states = (
            "UNKNOWN",
            "QUEUED",
            "RESERVED",
            "STARTING",
            "RUNNING",
            "COMPLETED",
            "FAILED",
            "CANCELLED",
        )
        return ManagedHostSnapshot(
            host_id=host_id,
            observed_at=self.clock.now(),
            harnesses=rows,
            resources=self.host.resource_snapshot(),
            fifo_request_ids=tuple(q.request.request_id for q in self.host.queue()),
            state_counts={s: sum(row.execution_status == s for row in rows) for s in states},
            risk_counts={
                risk: sum(row.current_risk == risk for row in rows) for risk in SecurityRisk
            },
            health_counts={
                health: sum(row.current_health == health for row in rows) for health in AgentHealth
            },
            freshness_counts={
                fresh: sum(row.report_freshness == fresh for row in rows)
                for fresh in ("UNKNOWN", "FRESH", "STALE")
            },
            unknown_execution_harness_ids=tuple(
                row.registration.harness_id for row in rows if row.execution_status == "UNKNOWN"
            ),
            unknown_security_harness_ids=tuple(
                row.registration.harness_id for row in rows if row.current_risk == "UNKNOWN"
            ),
        )

    @_atomic
    def recent_audit(
        self,
        *,
        limit: int = 100,
        harness_id: UUID | None = None,
        host_id: UUID | None = None,
    ) -> tuple[ReportAuditEvent, ...]:
        """Newest first; fixed structured metadata, without original Agent logs."""
        self._check_host(host_id)
        if type(limit) is not int or not 1 <= limit <= 512:
            raise ValueError("INVALID_AUDIT_QUERY_LIMIT")
        if harness_id is not None:
            self._registration(harness_id)
        sources = {
            entry.identity.source_id
            for entry in self._entries.values()
            if harness_id is None or entry.request.plan.context.harness_id == harness_id
        }
        return tuple(
            event
            for event in reversed(self.collector.store.audit())
            if harness_id is None or event.harness_id == harness_id or event.source_id in sources
        )[:limit]
