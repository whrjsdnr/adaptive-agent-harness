"""Opt-in durable composition of the existing inert Mock workflow.

Use this facade's methods for mutations, not its component objects. The latter
remain available for read-only inspection/legacy compatibility. This is not an
executor for real handles, a process liveness probe or an authentication service.
"""

from functools import wraps
from threading import RLock, get_ident
from typing import TYPE_CHECKING, Any, Self
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.mock_workflow import (
    MockWorkflowRequest,
    MockWorkflowReview,
    MockWorkflowSnapshot,
    fingerprint,
)
from adaptive_agent_harness.contracts.persistence import DeliveryReconciliation
from adaptive_agent_harness.contracts.reporting import ReportDeliveryReceipt, ReportEnvelope
from adaptive_agent_harness.contracts.scheduling import (
    HarnessQueueSnapshot,
    HostResourceAvailability,
)
from adaptive_agent_harness.contracts.security_report import SOCObservation
from adaptive_agent_harness.orchestration.mock_workflow import MockHarnessWorkflow
from adaptive_agent_harness.orchestration.state_codec import capture, restore
from adaptive_agent_harness.storage.harness_state import HarnessStateError, SQLiteHarnessStateStore

if TYPE_CHECKING:
    from adaptive_agent_harness.contracts.mock_optimization import MockOptimizationResult


def _atomic(method):
    @wraps(method)
    def operation(self, *args, **kwargs):
        with self._session_lock:
            if getattr(self, "_read_only_view", False):
                if method.__name__ not in (
                    "snapshot",
                    "harness_status",
                    "list_harnesses",
                    "host_status",
                    "unknown_harnesses",
                    "recent_audit",
                ):
                    raise HarnessStateError("STATE_DB_READ_ONLY")
                if self._depth:
                    return method(self, *args, **kwargs)
                self._depth, self._owner = 1, get_ident()
                try:
                    state = self._store.load()
                    if state is None or state.management is None:
                        raise HarnessStateError("CENTRAL_REGISTRY_MISSING_NO_IMPLICIT_UPGRADE")
                    # Query the recorded clock/state only. Discard derived memory
                    # observations on the next query; no recovery/checkpoint/ACK.
                    self._adopt(restore(state, recovered=False))
                    return method(self, *args, **kwargs)
                finally:
                    self._depth, self._owner = 0, None
            if self._failed:
                raise HarnessStateError("PERSISTENT_SESSION_REOPEN_REQUIRED")
            if self._depth:
                return method(self, *args, **kwargs)
            self._depth = 1
            self._owner = get_ident()
            generation = self._store.generation
            try:
                result = method(self, *args, **kwargs)
                self._checkpoint("CHECKPOINT")
                return result
            except BaseException as error:
                try:
                    state = self._store.load()
                    self._adopt(restore(state, recovered=self._store.generation != generation))
                except BaseException:
                    # If disk verification itself fails, preserve the last verified
                    # reservation ledger in memory, with no live-state assertion.
                    durable = getattr(self, "_last_durable", None)
                    if durable is not None:
                        self._adopt(restore(durable, recovered=True))
                    self._failed = True
                if isinstance(error, HarnessStateError):
                    self._failed = True
                raise
            finally:
                self._depth = 0
                self._owner = None

    return operation


class PersistentMockWorkflow(MockHarnessWorkflow):
    """Private SQLite ownership, atomic Mock mutations, explicit restart/reconciliation."""

    _supports_registry = False

    def __init__(self, state_store: SQLiteHarnessStateStore, **kwargs: Any) -> None:
        self._session_lock = RLock()
        self._depth, self._failed, self._store = 0, False, state_store
        state_store._claim_session(self)
        try:
            if state_store.load() is not None:
                raise HarnessStateError("EXISTING_SESSION_REQUIRES_RESUME")
            super().__init__(**kwargs)
            self._state_created_at = self.clock.now()
            self._bind_barriers()
            self._checkpoint("CHECKPOINT")
        except BaseException:
            state_store._release_session(self)
            raise

    def _bind_barriers(self):
        self._lock = self._session_lock
        self.host._checkpoint = self._checkpoint
        self.collector._checkpoint = self._checkpoint
        self.scheduler._checkpoint = self._checkpoint
        for component in (
            self.host,
            self.collector,
            self.scheduler,
            self.transport,
            self.clock,
            self.collector.store,
            self.collector.store.reports,
        ):
            component._persistence_guard = self._require_transaction

    def _require_transaction(self):
        if self._depth < 1 or self._owner != get_ident() or self._failed:
            raise HarnessStateError("PERSISTENT_FACADE_REQUIRED")

    def _adopt(self, workflow):
        self.__dict__.update(workflow.__dict__)
        self._bind_barriers()

    def _checkpoint(self, operation):
        try:
            state = capture(self)
            if operation == "CHECKPOINT":
                old = self._store.load()
                if old is not None and content_hash(old.model_dump(mode="json")) == content_hash(
                    state.model_dump(mode="json")
                ):
                    self._last_durable = old
                    return
            self._store.save(state, operation=operation)
            self._last_durable = state
        except HarnessStateError:
            self._failed = True
            raise
        except Exception:
            self._failed = True
            raise HarnessStateError("PERSISTENT_CHECKPOINT_FAILED") from None

    @classmethod
    def resume(cls, state_store: SQLiteHarnessStateStore) -> Self:
        instance = cls.__new__(cls)
        instance._session_lock = RLock()
        instance._depth, instance._failed, instance._store = 0, False, state_store
        state_store._claim_session(instance)
        try:
            state = state_store.load()
            if state is None:
                raise HarnessStateError("NO_PERSISTED_SESSION")
            if state.management is not None and not cls._supports_registry:
                raise HarnessStateError("CENTRAL_MANAGER_REQUIRED")
            instance._adopt(restore(state, recovered=True))
            instance._depth, instance._owner = 1, get_ident()
            for source_id in instance.collector._sources:
                instance.collector.store.append(
                    now=instance.clock.now(), source_id=source_id, code="RECOVERED"
                )
            instance._checkpoint("RECOVERY")
        except BaseException:
            state_store._release_session(instance)
            raise
        finally:
            instance._depth, instance._owner = 0, None
        return instance

    @_atomic
    def submit(self, request: MockWorkflowRequest, review: MockWorkflowReview) -> UUID:
        return super().submit(request, review)

    @_atomic
    def submit_optimized(
        self,
        result: "MockOptimizationResult",
        request: MockWorkflowRequest,
        review: MockWorkflowReview,
    ) -> UUID:
        return super().submit_optimized(result, request, review)

    @_atomic
    def dispatch_next(self) -> UUID | None:
        return super().dispatch_next()

    @_atomic
    def set_observation(self, workflow_id: UUID, observation: SOCObservation | None) -> None:
        return super().set_observation(workflow_id, observation)

    @_atomic
    def tick(self) -> tuple[MockWorkflowSnapshot, ...]:
        return super().tick()

    @_atomic
    def cancel(self, workflow_id: UUID) -> MockWorkflowSnapshot:
        return super().cancel(workflow_id)

    @_atomic
    def complete(self, workflow_id: UUID, *, exit_code: int = 0) -> MockWorkflowSnapshot:
        return super().complete(workflow_id, exit_code=exit_code)

    @_atomic
    def snapshot(self, workflow_id: UUID) -> MockWorkflowSnapshot:
        return super().snapshot(workflow_id)

    @_atomic
    def advance(self, seconds: int) -> None:
        self.clock.advance(seconds)

    @_atomic
    def update_availability(self, availability: HostResourceAvailability) -> None:
        self.host.update_availability(availability)

    @_atomic
    def reserve_next(self) -> HarnessQueueSnapshot | None:
        return self.host.reserve_next()

    @_atomic
    def start_reserved(self, workflow_id: UUID) -> HarnessQueueSnapshot:
        entry = self._entry(workflow_id, revalidate=True)
        if not entry.registered:
            raise ValueError("WORKFLOW_REPORTING_NOT_REGISTERED")
        if len(entry.events) >= self._max_events - 2:
            raise ValueError("WORKFLOW_EVENT_CAPACITY")
        result = self.host.start_reserved(entry.request.plan.context.request_id)
        self._event(
            entry,
            "START",
            "SIMULATED" if result.state == "RUNNING" else "UNKNOWN",
            fingerprint(result),
        )
        self.collector.snapshot(entry.identity.source_id)
        return result

    @_atomic
    def change_period(self, workflow_id: UUID, interval_seconds: int) -> None:
        entry = self._entry(workflow_id)
        self.scheduler.change_period(entry.identity.source_id, interval_seconds)

    @_atomic
    def receive(self, envelope: ReportEnvelope) -> ReportDeliveryReceipt:
        """Same admission checks, with durable receipt before ACK becomes visible."""
        return self.collector.receive(envelope)

    @_atomic
    def confirm_termination(
        self, workflow_id: UUID, *, expected_request_sha256: str, exit_code: int
    ) -> MockWorkflowSnapshot:
        """Explicit Mock observer declaration only; never infer exit from a report."""
        if type(exit_code) is not int:
            raise ValueError("CONFIRMED_EXIT_CODE_REQUIRED")
        entry = self._entry(workflow_id)
        context = entry.request.plan.context
        view = self.host.observe_request(context.request_id)
        if expected_request_sha256 != entry.review.request_sha256:
            raise ValueError("RECOVERY_CONFIRMATION_BINDING_MISMATCH")
        if view.runtime is None or view.runtime.state != "UNKNOWN":
            raise ValueError("RECOVERY_TERMINATION_NOT_PENDING")
        if len(entry.events) >= self._max_events:
            raise ValueError("WORKFLOW_EVENT_CAPACITY")
        if view.queue.state == "STARTING":
            # A recovered start was not confirmed. Explicitly close it as cancelled
            # after termination, rather than inventing STARTING -> successful start.
            self.host.cancel(context.request_id)
        self.host.finish(context.run_id, exit_code=exit_code)
        self._event(entry, "FINISH", "SIMULATED")
        return self.snapshot(workflow_id)

    @_atomic
    def reconcile_delivery(
        self, workflow_id: UUID, *, expected_envelope_sha256: str
    ) -> DeliveryReconciliation:
        """Manual local ACK reconciliation. An absent receipt proves no success."""
        entry = self._entry(workflow_id)
        return self.scheduler.reconcile_delivery(
            entry.identity.source_id, expected_envelope_sha256=expected_envelope_sha256
        )
