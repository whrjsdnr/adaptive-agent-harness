"""Durable composition of existing Porting, FIFO, Runtime and reporting adapters.

A checkpoint is an intent/observation, never an atomic transaction with Docker.
Unconfirmed effects retain their reservation after recovery. No automatic dispatch.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Self

if TYPE_CHECKING:
    from adaptive_agent_harness.contracts.adaptation import ExperimentOutcome, IncubationReport
    from adaptive_agent_harness.contracts.integration import IntegrationApproval
    from adaptive_agent_harness.contracts.managed_execution import ManagedExecutionApproval
    from adaptive_agent_harness.contracts.persistence import DeliveryReconciliation
    from adaptive_agent_harness.contracts.reporting import (
        ReportCollectionPolicy,
        ReportScheduleSnapshot,
        ReportSourceIdentity,
    )
    from adaptive_agent_harness.contracts.runtime import BaselineResult
    from adaptive_agent_harness.contracts.scheduling import (
        HarnessQueueSnapshot,
        HostResourceAvailability,
    )
    from adaptive_agent_harness.orchestration.baseline import Runtime
    from adaptive_agent_harness.orchestration.environments import (
        HostHarnessState,
        HostRequestObservation,
    )
    from adaptive_agent_harness.orchestration.incubation import IncubationEngine
    from adaptive_agent_harness.orchestration.platform_view import IntegratedManagementView
    from adaptive_agent_harness.porting.manager import CandidatePackage
    from adaptive_agent_harness.porting.soc_runtime import SOCObservationSource
    from adaptive_agent_harness.runtime.reconnection import DockerReconnection
    from adaptive_agent_harness.runtime.report_transport import ReportClock


import hashlib
import os
import stat
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock, local
from uuid import UUID, uuid4

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import (
    IntegratedExecutionRequest,
    IntegratedPlatformState,
    OnboardedAgent,
    PlatformConfiguration,
)
from adaptive_agent_harness.contracts.managed_execution import ManagedExecutionReceipt
from adaptive_agent_harness.contracts.management import HarnessRegistration, HarnessRegistryState
from adaptive_agent_harness.contracts.runtime_recovery import (
    ExecutionRecoveryState,
    RuntimeObservation,
    execution_identity,
)
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.orchestration.real_execution import ManagedBaselineHandle
from adaptive_agent_harness.orchestration.reporting import (
    CentralReportCollector,
    PeriodicReportScheduler,
)
from adaptive_agent_harness.orchestration.state_codec import (
    capture_host,
    capture_reports,
    capture_schedules,
    restore_host,
    restore_reports,
    restore_schedules,
)
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.onboarding import verify_onboarding
from adaptive_agent_harness.runtime.managed import ManagedDockerCLI
from adaptive_agent_harness.runtime.report_transport import InMemoryReportTransport
from adaptive_agent_harness.storage.baseline import JsonResultStore
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


class IntegratedHarnessPlatform:
    """Trusted local host facade. Merely opening it never starts/restarts an Agent.

    Runtime factories are trusted injection points for offline tests, not untrusted
    Agent callbacks or proof of container execution. SQLite owns the single writer.
    """

    def __init__(
        self,
        store: SQLiteHarnessStateStore,
        configuration: PlatformConfiguration,
        *,
        availability: HostResourceAvailability,
        host_id: UUID | None = None,
        runtime_factory: Callable[[ManagedExecutionApproval], Runtime] | None = None,
        clock: ReportClock | None = None,
        _state: IntegratedPlatformState | None = None,
    ) -> None:
        self.store, self.configuration = store, configuration
        self._lock, self._scope = RLock(), local()
        self._failed, self._closed = False, False
        self._runtime_factory = runtime_factory or ManagedDockerCLI
        self.porting = PortingManager()
        self.host = HostHarnessManager(
            configuration.capacity,
            max_concurrent=configuration.max_concurrent,
            availability=availability,
        )
        self.collector = CentralReportCollector(self.host, clock=clock)
        self.transport = InMemoryReportTransport(self.collector, self.collector.clock)
        self.scheduler = PeriodicReportScheduler(self.collector, self.transport)
        self._registrations, self._runs, self._handles = {}, {}, {}
        self._experiments = {}
        self._orphans = ()
        self._recovery_pending = set()
        self._registry = HarnessRegistryState(
            host_id=host_id or uuid4(), max_harnesses=configuration.max_harnesses
        )
        store._claim_session(self)
        try:
            if _state is None:
                if store.load() is not None:
                    raise ValueError("PLATFORM_ALREADY_INITIALIZED")
            else:
                self._registry = _state.management
                self._orphans = _state.orphans
                self._registrations = {r.context.harness_id: r for r in _state.registrations}
                self._runs = {r.execution.context.run_id: r for r in _state.runs}
                self._experiments = {r.record_id: r for r in _state.experiments}
                restore_host(self.host, _state.host, recovered=True)
                self._recovery_pending = {
                    r.request.run_id for r in _state.host.requests if r.reservation_held
                }
                restore_reports(self.collector, _state.reports, recovered=True)
                restore_schedules(self.host, self.scheduler, _state.schedules, {}, recovered=True)
            self.host._persistence_guard = self._guard
            self.host._checkpoint = self._checkpoint
            self.collector._persistence_guard = self._guard
            self.collector.store._persistence_guard = self._guard
            self.collector._checkpoint = self._checkpoint
            self.scheduler._persistence_guard = self._guard
            self.scheduler._checkpoint = self._checkpoint
            self.transport._persistence_guard = self._guard
            with self._operation():
                self._audit("RECOVERED" if _state else "REGISTERED")
                self._checkpoint("RECOVERY" if _state else "CHECKPOINT")
        except BaseException:
            store._release_session(self)
            raise

    @classmethod
    def resume(
        cls,
        store: SQLiteHarnessStateStore,
        *,
        runtime_factory: Callable[[ManagedExecutionApproval], Runtime] | None = None,
        clock: ReportClock | None = None,
    ) -> Self:
        state = store.load()
        if not isinstance(state, IntegratedPlatformState):
            raise ValueError("REAL_PLATFORM_CHECKPOINT_REQUIRED")
        return cls(
            store,
            state.configuration,
            availability=state.host.availability,
            runtime_factory=runtime_factory,
            clock=clock,
            _state=state,
        )

    def _guard(self):
        if self._failed or self._closed:
            raise ValueError("PLATFORM_SESSION_UNAVAILABLE")
        if not getattr(self._scope, "depth", 0):
            raise ValueError("PLATFORM_MUTATION_INTERFACE_REQUIRED")

    @contextmanager
    def _operation(self):
        if self._failed or self._closed:
            raise ValueError("PLATFORM_SESSION_UNAVAILABLE")
        self._scope.depth = getattr(self._scope, "depth", 0) + 1
        try:
            yield
        finally:
            self._scope.depth -= 1

    def _audit(self, code, row=None):
        self.collector.store.append(
            now=self.collector.clock.now(),
            source_id=None,
            code=code,
            harness_id=row.execution.context.harness_id if row else None,
            registration_sha256=row.execution.subject_sha256 if row else None,
        )

    def _journal(self, run_id, stage, evidence=None):
        row = self._runs[run_id]
        if row.recovery is None:
            return  # Legacy records are not silently upgraded into new execution evidence.
        recovery = row.recovery.append(
            stage, self.collector.clock.now(), evidence or row.recovery.identity.digest
        )
        self._runs[run_id] = row.model_copy(update={"recovery": recovery})

    def _checkpoint(self, operation="CHECKPOINT"):
        self._guard()
        with self._lock, self.host._lock:
            try:
                now = self.collector.clock.now()
                state = IntegratedPlatformState(
                    clock=now,
                    configuration=self.configuration,
                    management=self._registry,
                    host=capture_host(self.host, now),
                    reports=capture_reports(self.collector, now),
                    schedules=capture_schedules(self.scheduler, now),
                    registrations=tuple(self._registrations.values()),
                    runs=tuple(self._runs.values()),
                    experiments=tuple(self._experiments.values()),
                    orphans=self._orphans,
                )
                self.store.save(state, operation=operation)
            except BaseException:
                # No further start, dispatch, mutation or resource admission is permitted.
                # The last committed reservation remains authoritative on restart.
                self._failed = True
                raise

    def register(self, record: OnboardedAgent) -> UUID:
        record = OnboardedAgent.model_validate_json(record.model_dump_json())
        verify_onboarding(self.porting, record)
        with self._operation(), self._lock:
            identity = record.context.harness_id
            if identity in self._registrations:
                raise ValueError("DUPLICATE_HARNESS_REGISTRATION")
            registration = HarnessRegistration(
                harness_id=identity,
                agent_id=record.context.agent_id,
                host_id=self._registry.host_id,
                resource_budget=record.specification.resource_limits,
                registered_at=datetime.now(UTC),
                execution_evidence="STATIC",
                verification_status="STATIC_VERIFIED",
            )
            registry = HarnessRegistryState.model_validate(
                {
                    **self._registry.model_dump(),
                    "registrations": (*self._registry.registrations, registration),
                }
            )
            self.collector.store.require_audit_capacity()
            self._registry = registry
            self._registrations[identity] = record
            from adaptive_agent_harness.contracts.base import content_hash

            self.collector.store.append(
                now=self.collector.clock.now(),
                source_id=None,
                code="HARNESS_REGISTERED",
                harness_id=identity,
                agent_id=record.context.agent_id,
                host_id=registry.host_id,
                registration_sha256=content_hash(registration.model_dump(mode="json")),
            )
            self._checkpoint()
            return identity

    def onboard(self, source: Path, **configuration) -> OnboardedAgent:
        """Static preparation and durable registration; no execution permission."""
        record = self.porting.onboard_agent(source, **configuration)
        self.register(record)
        return record

    def execution_context(self, run_id: UUID):
        """Derived receipt scope; does not promote requirements, FIT or deployment."""
        from adaptive_agent_harness.contracts.integration import VerificationLevel

        row = self._runs[run_id]
        observed = self.host.observe_request(row.queue_request.request_id)
        status = (
            "UNKNOWN"
            if observed.runtime and observed.runtime.state == "UNKNOWN"
            else observed.queue.state
        )
        level = VerificationLevel.STATIC
        if row.receipt_sha256:
            (result,) = self.baseline_results((run_id,))
            if result.runtime.execution_started and result.runtime.limits_verified.value is True:
                level = VerificationLevel.CONTAINER
        reports = [
            s for s in self.collector.store._latest.values() if s[0].binding.run_id == run_id
        ]
        return row.execution.context.model_copy(
            update={
                "execution_status": status,
                "verification_level": level,
                "benchmark_id": row.benchmark.benchmark_id if row.benchmark else None,
                "report_id": reports[-1][0].report_id if reports else None,
            }
        )

    def _validate_request(self, execution):
        execution = IntegratedExecutionRequest.model_validate_json(execution.model_dump_json())
        execution.require_execution()
        record = self._registrations[execution.context.harness_id]
        expected = record.context.model_copy(
            update={
                "run_id": execution.context.run_id,
                "execution_approval_id": execution.context.execution_approval_id,
                "candidate_id": execution.context.candidate_id,
                "execution_status": "PLANNED",
            }
        )
        if execution.context != expected:
            raise ValueError("REGISTERED_EXECUTION_CONTEXT_MISMATCH")
        if record.blockers or record.environment.readiness == "ENVIRONMENT_NOT_READY":
            raise ValueError("ENVIRONMENT_NOT_READY")
        from adaptive_agent_harness.contracts.integration import require_trial_namespace_policy

        require_trial_namespace_policy(self.configuration, execution.runtime_approval)
        verify_onboarding(self.porting, record)
        output = Path(execution.output_directory)
        source, package = Path(record.agent.source.root), Path(record.package_directory)
        if any(output.is_relative_to(p) or p.is_relative_to(output) for p in (source, package)):
            raise ValueError("EXECUTION_OUTPUT_INPUT_OVERLAP")
        return execution, record

    def _make_handle(self, execution, record):
        runtime = self._runtime_factory(execution.runtime_approval)
        if any(h.runtime is runtime and not h._done.is_set() for h in self._handles.values()):
            raise ValueError("RUNTIME_ADAPTER_ALREADY_BOUND")
        identity = execution_identity(
            execution, self._registry.host_id, self.configuration, record.specification
        )
        runtime.additional_labels = {
            **identity.labels,
            "aah.context": execution.context.digest,
            "aah.package": execution.context.package_sha256,
            "aah.specification": execution.context.harness_specification_sha256,
        }

        def observe(event: str, identifier: str) -> None:
            with self._operation(), self._lock:
                row = self._runs[execution.context.run_id]
                if event == "IMAGE_BUILT":
                    row = row.model_copy(update={"image_id": identifier})
                else:
                    execution.require_execution()
                    current = runtime.inspect(identifier)
                    if current.get("Image") != row.image_id or any(
                        current.get("Config", {}).get("Labels", {}).get(key) != value
                        for key, value in runtime.additional_labels.items()
                    ):
                        raise ValueError("PROCESS_IMAGE_BINDING_MISMATCH")
                    row = row.model_copy(update={"container_id": current["Id"]})
                self._runs[execution.context.run_id] = row
                if event != "IMAGE_BUILT":
                    self._journal(
                        execution.context.run_id,
                        "CONTAINER_IDENTIFIED",
                        content_hash({"id": row.container_id, "image": row.image_id}),
                    )
                    if event == "PROCESS_STARTED":
                        self._journal(execution.context.run_id, "START_CONFIRMED")
                self._checkpoint()

        runtime.image_observer = lambda identifier: observe("IMAGE_BUILT", identifier)

        def observe_daemon(info: dict) -> None:
            if not isinstance(info.get("ID"), str) or not info["ID"]:
                raise ValueError("DAEMON_IDENTITY_UNKNOWN")
            with self._operation(), self._lock:
                row = self._runs[execution.context.run_id]
                self._runs[execution.context.run_id] = row.model_copy(
                    update={"daemon_id": info["ID"]}
                )
                self._checkpoint()

        runtime.daemon_observer = observe_daemon
        store = JsonResultStore(Path(execution.output_directory))
        handle = ManagedBaselineHandle(
            package=Path(record.package_directory),
            approval=execution.runtime_approval,
            plan=execution.baseline_plan,
            agent=record.agent,
            host=record.host,
            target=record.target,
            runtime=runtime,
            store=store,
            manager=self.host,
            observer=observe,
            request=self._runs[execution.context.run_id].queue_request
            if execution.context.run_id in self._runs
            else None,
        )
        return handle

    def submit(self, execution: IntegratedExecutionRequest) -> UUID:
        with self._operation(), self._lock:
            execution, record = self._validate_request(execution)
            run = execution.context.run_id
            if run in self._runs or any(
                r.execution.context.harness_id == record.context.harness_id
                and self.host.status(r.queue_request.request_id).state
                in ("QUEUED", "RESERVED", "STARTING", "RUNNING")
                for r in self._runs.values()
            ):
                raise ValueError("DUPLICATE_ACTIVE_HARNESS_OR_RUN")
            used = {a.approval_id for r in self._runs.values() for a in r.execution.approvals}
            if any(a.approval_id in used for a in execution.approvals):
                raise ValueError("PLATFORM_APPROVAL_REPLAY")
            from adaptive_agent_harness.contracts.integration import StoredIntegratedRun

            self.collector.store.require_audit_capacity()
            handle = self._make_handle(execution, record)
            self.host.submit(handle.request, handle)
            self._handles[run] = handle
            self._runs[run] = StoredIntegratedRun(
                execution=execution,
                queue_request=handle.request,
                recovery=ExecutionRecoveryState(
                    identity=execution_identity(
                        execution, self._registry.host_id, self.configuration, record.specification
                    )
                ),
            )
            self._journal(run, "EXECUTION_INTENT")
            self._audit("HOST_CHANGED", self._runs[run])
            self._checkpoint()
            return handle.request.request_id

    def dispatch_next(
        self, *, availability: HostResourceAvailability, expected_run_id: UUID | None = None
    ) -> HarnessQueueSnapshot | None:
        with self._operation():
            with self._lock:
                if self._recovery_pending or self._orphans:
                    raise ValueError("RUNTIME_RECONCILIATION_REQUIRED")
                self.host.update_availability(availability)
                queued = self.host.queue()
                if not queued:
                    return None
                run = queued[0].request.run_id
                if expected_run_id is not None and run != expected_run_id:
                    raise ValueError("FIFO_PREDECESSOR_PENDING")
                row = self._runs[run]
                if row.approval_consumed:
                    raise ValueError("CONSUMED_EXECUTION_CANNOT_RESTART")
                execution, record = self._validate_request(row.execution)
                if run not in self._handles:
                    handle = self._make_handle(execution, record)
                    if handle.request.run_id != row.queue_request.run_id:
                        raise ValueError("RECOVERED_QUEUE_BINDING_MISMATCH")
                    self._handles[run] = handle
                    self.host.bind_queued_handle(row.queue_request.request_id, handle)
                selected = self.host.reserve_next()
                if selected is None:
                    self._checkpoint()
                    return None
                self._runs[run] = row.model_copy(update={"approval_consumed": True})
                self._journal(run, "RESOURCE_RESERVED")
                self._journal(run, "START_REQUESTED")
                self._audit("HOST_CHANGED", self._runs[run])
                self._checkpoint("BEFORE_START")
            # Worker checkpoints must not contend with a lock held by start().
            try:
                result = self.host.start_reserved(selected.request.request_id)
            finally:
                if not self._failed:
                    with self._lock:
                        self._checkpoint()
            return result

    def poll(self, run_id: UUID) -> ManagedExecutionReceipt | None:
        with self._operation(), self._lock:
            row = self._runs[run_id]
            handle = self._handles.get(run_id)
            receipt = handle.receipt() if handle else None
            # Live workers signal completion only after unlinking the atomic-save
            # temporary hardlink. Never race that publication via recovery reads.
            if receipt is None and handle is None:
                # Restart recovery can inspect an already-published immutable receipt,
                # never infer completion from a missing container or auto-rerun.
                path = Path(row.execution.output_directory) / f"{run_id}.receipt.json"
                if path.exists():
                    raw = self._receipt_bytes(path)
                    receipt = ManagedExecutionReceipt.model_validate_json(raw)
            if receipt is None:
                return None
            if receipt.approval != row.execution.runtime_approval:
                raise ValueError("RECOVERED_RECEIPT_BINDING_MISMATCH")
            path = Path(row.execution.output_directory) / f"{run_id}.receipt.json"
            raw = self._receipt_bytes(path)
            digest = hashlib.sha256(raw).hexdigest()
            if ManagedExecutionReceipt.model_validate_json(raw) != receipt:
                raise ValueError("RECEIPT_FILE_CHANGED")
            if row.receipt_sha256 is not None and row.receipt_sha256 != digest:
                raise ValueError("RECEIPT_HASH_CHANGED")
            if (
                row.receipt_sha256 == digest
                and not self.host.status(row.queue_request.request_id).reservation_held
            ):
                return receipt
            self._runs[run_id] = row.model_copy(
                update={
                    "receipt_path": str(path),
                    "receipt_sha256": digest,
                    "benchmark": receipt.result.benchmark,
                }
            )
            if receipt.result.runtime.termination_confirmed:
                self._journal(run_id, "TERMINATION_OBSERVED", digest)
            self._checkpoint("RECONCILE")  # Receipt is durable before reservation release.
            if handle is not None:
                handle.reconcile(self.host)
                if not self.host.status(row.queue_request.request_id).reservation_held:
                    self._journal(run_id, "RESOURCE_RELEASED", digest)
                self._audit("HOST_CHANGED", self._runs[run_id])
                self._checkpoint("RECONCILE")
            # Recovered receipts alone cannot prove current daemon/container absence.
            return receipt

    @staticmethod
    def _receipt_bytes(path: Path) -> bytes:
        from adaptive_agent_harness.data.local import regular_file

        JsonResultStore(path.parent).require_private_directory()
        with regular_file(path.parent, path.name) as stream:
            info = os.fstat(stream.fileno())
            if (
                info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
            ):
                raise ValueError("PRIVATE_RECEIPT_FILE_REQUIRED")
            raw = stream.read(16 * 1024**2 + 1)
        if len(raw) > 16 * 1024**2:
            raise ValueError("RECEIPT_SIZE_LIMIT")
        return raw

    def cancel(
        self, run_id: UUID, *, termination_approval: IntegrationApproval | None = None
    ) -> HarnessQueueSnapshot:
        with self._operation():
            with self._lock:
                row = self._runs[run_id]
                reserved_before = self.host.status(row.queue_request.request_id).reservation_held
                from adaptive_agent_harness.contracts.integration import IntegrationAction

                grant = termination_approval or next(
                    (a for a in row.execution.approvals if a.action == IntegrationAction.TERMINATE),
                    None,
                )
                if grant is None:
                    raise ValueError("TERMINATION_APPROVAL_REQUIRED")
                grant.require(IntegrationAction.TERMINATE, row.execution.subject_sha256)
                self._record_termination_grant(row, grant)
                self._journal(run_id, "STOP_REQUESTED", content_hash(grant.model_dump(mode="json")))
                self._checkpoint("BEFORE_STOP")
            result = self.host.cancel(row.queue_request.request_id)
            with self._lock:
                if not self.host.status(row.queue_request.request_id).reservation_held:
                    self._recovery_pending.discard(run_id)
                    if reserved_before:
                        self._journal(run_id, "RESOURCE_RELEASED")
                self._audit("HOST_CHANGED", row)
                self._checkpoint()
            return result

    def _record_termination_grant(self, row, grant) -> None:
        from adaptive_agent_harness.contracts.base import content_hash

        previous = next(
            (a for a in row.termination_approvals if a.approval_id == grant.approval_id), None
        )
        if previous is not None:
            if content_hash(previous.model_dump(mode="json")) != content_hash(
                grant.model_dump(mode="json")
            ):
                raise ValueError("TERMINATION_APPROVAL_ID_REUSED")
            return
        self._runs[row.execution.context.run_id] = type(row).model_validate(
            {**row.model_dump(), "termination_approvals": (*row.termination_approvals, grant)}
        )

    def register_report_source(
        self,
        identity: ReportSourceIdentity,
        provider: SOCObservationSource,
        policy: ReportCollectionPolicy | None = None,
    ) -> None:
        """A trusted read-only provider, not a fabricated report from Runtime health."""
        with self._operation(), self._lock:
            binding = identity.binding
            row = self._runs.get(binding.run_id)
            if row is None or (binding.agent_id, binding.harness_id, binding.request_id) != (
                row.execution.context.agent_id,
                row.execution.context.harness_id,
                row.queue_request.request_id,
            ):
                raise ValueError("REPORT_RUNTIME_BINDING_MISMATCH")
            if binding.agent_source_sha256 != row.execution.context.source_sha256:
                raise ValueError("REPORT_SOURCE_HASH_MISMATCH")
            if identity.transport_evidence != "LOCAL_UNAUTHENTICATED":
                raise ValueError("REAL_REPORT_SOURCE_REQUIRED")
            self.scheduler.register(identity, provider, policy=policy)
            self._checkpoint()

    def _record_recovery_grant(self, run_id, approval):
        row = self._runs[run_id]
        previous = next(
            (a for a in row.reconciliation_approvals if a.approval_id == approval.approval_id), None
        )
        if previous is not None:
            if previous != approval:
                raise ValueError("RECOVERY_APPROVAL_ID_REUSED")
            return
        self._runs[run_id] = type(row).model_validate(
            row.model_dump()
            | {"reconciliation_approvals": (*row.reconciliation_approvals, approval)}
        )

    def inspect_orphans(self, run_id: UUID, *, approval=None, dry_run=True, recovery_factory=None):
        """Inventory using a known daemon binding; never attach, stop or delete."""
        from adaptive_agent_harness.contracts.integration import IntegrationAction
        from adaptive_agent_harness.contracts.runtime_recovery import OrphanObservation
        from adaptive_agent_harness.runtime.reconnection import DockerReconnection

        with self._operation(), self._lock:
            row = self._runs[run_id]
            if not dry_run:
                if approval is None:
                    raise ValueError("RECOVERY_APPROVAL_REQUIRED")
                approval.require(IntegrationAction.RECONCILE, row.execution.subject_sha256)
            observer = (recovery_factory or DockerReconnection)(
                row, self._registrations[row.execution.context.harness_id]
            )
            records = tuple(
                OrphanObservation.model_validate(r)
                for r in observer.orphan_candidates(
                    {r.container_id for r in self._runs.values() if r.container_id}
                )
            )
            if not dry_run:
                self._record_recovery_grant(run_id, approval)
                retained = {r.container_id: r for r in self._orphans}
                retained.update({r.container_id: r for r in records})
                self._orphans = tuple(retained.values())
                self._audit("RECOVERED", row)
                self._checkpoint("RECONCILE")
            return records

    def cleanup_recovered_runtime(
        self, run_id: UUID, *, approval: IntegrationApproval, recovery_factory=None
    ) -> bool:
        """Explicit cleanup of an identity-verified exited process; no inferred exit."""
        from adaptive_agent_harness.contracts.integration import IntegrationAction
        from adaptive_agent_harness.runtime.reconnection import DockerReconnection

        with self._operation(), self._lock:
            row = self._runs[run_id]
            approval.require(IntegrationAction.TERMINATE, row.execution.subject_sha256)
            if (
                run_id in self._handles
                or self.host.status(row.queue_request.request_id).reservation_held
            ):
                raise ValueError("TERMINATION_RECONCILIATION_REQUIRED")
            if (
                row.recovery is None
                or row.recovery.observation is None
                or row.recovery.observation.decision != "TERMINATED_CONFIRMED"
            ):
                raise ValueError("TERMINATION_EVIDENCE_REQUIRED")
            observer = (recovery_factory or DockerReconnection)(
                row,
                self._registrations[row.execution.context.harness_id],
                termination_approval=approval,
            )
            current = observer.reconcile_observation()
            if (
                current.decision != "TERMINATED_CONFIRMED"
                or current.container_id != row.recovery.observation.container_id
                or current.evidence_sha256 != row.recovery.observation.evidence_sha256
            ):
                raise ValueError("TERMINATION_EVIDENCE_CHANGED")
            self._record_termination_grant(row, approval)
            self._journal(run_id, "STOP_REQUESTED", content_hash(approval.model_dump(mode="json")))
            self._checkpoint("BEFORE_STOP")
            cleaned = observer.stop()
            self._journal(
                run_id,
                "RECONCILIATION_REQUIRED",
                content_hash(
                    {
                        "cleanup_confirmed": cleaned,
                        "container_id": current.container_id,
                        "approval": approval.model_dump(mode="json"),
                    }
                ),
            )
            self._audit("HOST_CHANGED", row)
            self._checkpoint("RECONCILE")
            return cleaned

    def recover_runtime(
        self,
        run_id: UUID,
        *,
        approval: IntegrationApproval | None = None,
        dry_run: bool = True,
        recovery_factory=None,
    ) -> RuntimeObservation:
        """Explicit read-only observation, or separately approved durable reconciliation.

        No start/stop/remove calls. A fresh observation is made before mutation;
        a dry-run result cannot be replayed as authority. A TERMINATED result says
        nothing about functional quality or cleanup of the stopped container.
        """
        from adaptive_agent_harness.contracts.integration import IntegrationAction
        from adaptive_agent_harness.runtime.reconnection import DockerReconnection

        with self._operation(), self._lock:
            row = self._runs[run_id]
            now = self.collector.clock.now()
            if run_id in self._handles:
                raise ValueError("LIVE_WORKER_MUST_USE_POLL")
            if not dry_run:
                if approval is None:
                    raise ValueError("RECOVERY_APPROVAL_REQUIRED")
                approval.require(IntegrationAction.RECONCILE, row.execution.subject_sha256)
            if self.configuration.require_separate_user_namespace:
                raise ValueError("USER_NAMESPACE_UNVERIFIED")
            record = self._registrations[row.execution.context.harness_id]
            if not row.approval_consumed:
                return RuntimeObservation(
                    decision="UNAUTHORIZED", reason="NO_CONSUMED_START_INTENT", observed_at=now
                )
            if row.recovery is None:
                return RuntimeObservation(
                    decision="UNKNOWN", reason="LEGACY_IDENTITY_UNAVAILABLE", observed_at=now
                )
            if (
                row.recovery.identity.digest
                != execution_identity(
                    row.execution, self._registry.host_id, self.configuration, record.specification
                ).digest
            ):
                raise ValueError("RUNTIME_IDENTITY_BINDING_MISMATCH")
            verify_onboarding(self.porting, record, check_source=False)
            observer = (recovery_factory or DockerReconnection)(row, record)
            result = observer.reconcile_observation()
            result = RuntimeObservation.model_validate_json(result.model_dump_json())
            if result.decision in ("REATTACHABLE", "TERMINATED_CONFIRMED") and (
                result.image_id != row.image_id
                or (row.container_id is not None and result.container_id != row.container_id)
            ):
                result = RuntimeObservation(
                    decision="CONFLICT", reason="OBSERVER_IDENTITY_MISMATCH", observed_at=now
                )
            if result.decision == "TERMINATED_CONFIRMED" and row.receipt_sha256:
                (baseline,) = self.baseline_results((run_id,))
                if (
                    baseline.runtime.container_id != result.container_id
                    or baseline.runtime.exit_code.value != result.exit_code
                ):
                    result = RuntimeObservation(
                        decision="CONFLICT", reason="RECEIPT_EXIT_MISMATCH", observed_at=now
                    )
            if dry_run:
                return result
            # A stopped live-worker receipt may have been published while Manager was down.
            # Missing container alone remains UNKNOWN. Never synthesize a performance receipt.
            if result.reason == "CONTAINER_NOT_FOUND":
                receipt = self.poll(run_id)
                if receipt and receipt.result.runtime.termination_confirmed:
                    previous = row.recovery.observation
                    if (
                        previous
                        and previous.decision == "TERMINATED_CONFIRMED"
                        and receipt.result.runtime.container_id == previous.container_id
                        and receipt.result.runtime.exit_code.value == previous.exit_code
                    ):
                        result = previous
            recovery = row.recovery.model_copy(update={"observation": result})
            current = self._runs[run_id]
            self._runs[run_id] = current.model_copy(
                update={
                    "recovery": recovery,
                    "container_id": result.container_id or current.container_id,
                }
            )
            if result.container_id is not None and result.decision in (
                "REATTACHABLE",
                "TERMINATED_CONFIRMED",
            ):
                self._journal(
                    run_id,
                    "CONTAINER_IDENTIFIED",
                    content_hash({"id": result.container_id, "image": result.image_id}),
                )
            self._journal(
                run_id,
                "TERMINATION_OBSERVED"
                if result.decision == "TERMINATED_CONFIRMED"
                else "RECONCILIATION_REQUIRED",
                content_hash(
                    {
                        "observation": result.model_dump(mode="json"),
                        "approval": approval.model_dump(mode="json"),
                    }
                ),
            )
            self._record_recovery_grant(run_id, approval)
            self._audit("RECOVERED", row)
            self._checkpoint("RECONCILE")  # Durable evidence BEFORE any release.
            queue = self.host.status(row.queue_request.request_id)
            if queue.reservation_held:
                if result.decision == "REATTACHABLE":
                    self.host.mark_unknown(run_id)
                    self.host.reconnect(row.queue_request.request_id, observer, running=True)
                    self._recovery_pending.discard(run_id)
                elif result.decision == "TERMINATED_CONFIRMED":
                    self.host.finish(run_id, exit_code=result.exit_code)
                    self._journal(run_id, "RESOURCE_RELEASED", result.evidence_sha256)
                    self._recovery_pending.discard(run_id)
                else:
                    self.host.mark_unknown(run_id)
                    self._recovery_pending.add(run_id)
            self._checkpoint("RECONCILE")
            return result

    def reconcile_runtime(
        self,
        run_id: UUID,
        *,
        termination_approval: IntegrationApproval | None = None,
        recovery_factory: Callable[..., DockerReconnection] | None = None,
    ) -> HostHarnessState | HostRequestObservation:
        """Explicit observation/reconnection, never implicit execution on resume.

        A terminal process without a receipt remains an unknown functional outcome.
        A separate current termination grant can confirm cleanup/cancellation.
        """
        from adaptive_agent_harness.runtime.reconnection import DockerReconnection

        if termination_approval is None:
            raise ValueError("RECOVERY_APPROVAL_REQUIRED")
        with self._operation():
            with self._lock:
                row = self._runs[run_id]
                if self.configuration.require_separate_user_namespace:
                    raise ValueError("USER_NAMESPACE_UNVERIFIED")
                if run_id in self._handles:
                    raise ValueError("LIVE_WORKER_MUST_USE_POLL")
                record = self._registrations[row.execution.context.harness_id]
                verify_onboarding(self.porting, record, check_source=False)
                observer = (recovery_factory or DockerReconnection)(
                    row, record, termination_approval=termination_approval
                )
            observed = observer.observe()
            with self._lock:
                if termination_approval is not None:
                    from adaptive_agent_harness.contracts.integration import IntegrationAction

                    termination_approval.require(
                        IntegrationAction.TERMINATE, row.execution.subject_sha256
                    )
                    self._record_termination_grant(row, termination_approval)
                self.host.mark_unknown(run_id)
                self.host.reconnect(
                    row.queue_request.request_id,
                    observer,
                    running=bool(observed and observed.get("Running") is True),
                )
                self._audit("RECOVERED", row)
                self._checkpoint("RECONCILE")
            if termination_approval is not None:
                result = self.host.stop(run_id)
                with self._lock:
                    self._audit("HOST_CHANGED", row)
                    self._checkpoint("RECONCILE")
                return result
            return self.host.observe_request(row.queue_request.request_id)

    def tick_reports(self) -> tuple[ReportScheduleSnapshot, ...]:
        with self._operation(), self._lock:
            if not self.scheduler._entries:
                return ()  # No fake heartbeat/audit or repeated full-DB commit without a source.
            result = self.scheduler.tick()
            self._checkpoint()
            return result

    def reconcile_report_delivery(
        self, source_id: UUID, *, expected_envelope_sha256: str
    ) -> DeliveryReconciliation:
        """An exact durable ACK may clear an outbox; no delivery/Run auto retry."""
        with self._operation(), self._lock:
            return self.scheduler.reconcile_delivery(
                source_id, expected_envelope_sha256=expected_envelope_sha256
            )

    def resume_reports(
        self, source_id: UUID, provider: SOCObservationSource, *, expected_source_sha256: str
    ) -> None:
        """Explicit read-only provider rebind; actual runtime must already be confirmed."""
        with self._operation(), self._lock:
            self.scheduler.resume_source(
                source_id, provider, expected_source_sha256=expected_source_sha256
            )
            self._checkpoint()

    def service_once(self) -> dict:
        """Caller-driven observation/report tick; never dispatch, retry execution or stop."""
        completed = []
        for run_id in tuple(self._handles):
            row = self._runs[run_id]
            if self.host.status(row.queue_request.request_id).reservation_held:
                if self.poll(run_id) is not None:
                    completed.append(str(run_id))
        schedules = self.tick_reports()
        return {
            "completed_run_ids": completed,
            "report_schedules": [s.model_dump(mode="json") for s in schedules],
            "automatic_execution": False,
        }

    def management_view(self) -> IntegratedManagementView:
        from .platform_view import IntegratedManagementView

        return IntegratedManagementView(self.store.load())

    def incubation_engine(
        self,
        *,
        tickets: tuple[IntegratedExecutionRequest, ...],
        packages: dict[UUID, CandidatePackage],
        experiment_directory: Path,
        availability: Callable[[], HostResourceAvailability],
        stop_on_failed_run: bool = False,
    ) -> IncubationEngine:
        """Existing engine/planner/evaluator; all execution uses this Host's FIFO."""
        from .host_runner import (
            HostBaselineRunner,
            HostCandidateExecutor,
            PlatformExperimentStore,
            ReviewedCandidatePorting,
        )
        from .incubation import IncubationEngine

        runner = HostBaselineRunner(
            self, tuple(tickets), availability=availability, stop_on_failed_run=stop_on_failed_run
        )
        store = PlatformExperimentStore(self, Path(experiment_directory))
        return IncubationEngine(
            HostCandidateExecutor(self, runner, ReviewedCandidatePorting(packages), store), store
        )

    def baseline_results(self, run_ids: tuple[UUID, ...]) -> tuple[BaselineResult, ...]:
        """Read immutable receipt-bound results, not caller-supplied measurements."""
        results = []
        for run_id in run_ids:
            row = self._runs[run_id]
            if not row.receipt_path or not row.receipt_sha256:
                raise ValueError("BASELINE_RECEIPT_REQUIRED")
            path = Path(row.receipt_path)
            raw = self._receipt_bytes(path)
            if len(raw) > 16 * 1024**2 or hashlib.sha256(raw).hexdigest() != row.receipt_sha256:
                raise ValueError("BASELINE_RECEIPT_CHANGED")
            receipt = ManagedExecutionReceipt.model_validate_json(raw)
            if (
                receipt.approval != row.execution.runtime_approval
                or receipt.result.benchmark != row.benchmark
            ):
                raise ValueError("BASELINE_RECEIPT_BINDING_MISMATCH")
            results.append(receipt.result)
        return tuple(results)

    def record_experiment(self, record: ExperimentOutcome | IncubationReport, path: Path) -> Path:
        from adaptive_agent_harness.contracts.adaptation import ExperimentOutcome, IncubationReport
        from adaptive_agent_harness.contracts.integration import StoredExperimentReference

        if not isinstance(record, (ExperimentOutcome, IncubationReport)):
            raise ValueError("REAL_EXPERIMENT_RECORD_REQUIRED")
        raw, _ = read_regular(path.parent, path.name, 16 * 1024**2)
        if type(record).model_validate_json(raw) != record:
            raise ValueError("EXPERIMENT_FILE_CHANGED")
        outcomes = (record,) if isinstance(record, ExperimentOutcome) else record.outcomes
        baseline_ids = (
            record.request.plan.experiment.baseline_run_ids
            if isinstance(record, ExperimentOutcome)
            else record.baseline_run_ids
        )
        self.baseline_results(baseline_ids)
        for outcome in outcomes:
            candidate = outcome.request.plan.candidate
            if any(
                self._runs.get(r.runtime.run_id) is None
                or self._runs[r.runtime.run_id].execution.context.candidate_id
                != candidate.candidate_id
                or r.benchmark.harness_id != candidate.resulting_harness_id
                or r.benchmark.agent_id != candidate.agent_id
                for r in outcome.results
            ):
                raise ValueError("EXPERIMENT_CANDIDATE_RUN_BINDING_MISMATCH")
        results = tuple(r for outcome in outcomes for r in outcome.results)
        for result in results:
            row = self._runs.get(result.runtime.run_id)
            if row is None or self.baseline_results((result.runtime.run_id,)) != (result,):
                raise ValueError("EXPERIMENT_WITHOUT_HOST_RECEIPT")
        reference = StoredExperimentReference(
            record_id=record.experiment_id
            if isinstance(record, ExperimentOutcome)
            else record.session_id,
            kind="EXPERIMENT" if isinstance(record, ExperimentOutcome) else "INCUBATION",
            path=str(path),
            sha256=hashlib.sha256(raw).hexdigest(),
            run_ids=tuple(r.runtime.run_id for r in results),
            candidate_id=record.request.plan.candidate.candidate_id
            if isinstance(record, ExperimentOutcome)
            else record.selected_candidate_id,
            status=record.status if isinstance(record, ExperimentOutcome) else record.stop_reason,
        )
        with self._operation(), self._lock:
            if reference.record_id in self._experiments:
                raise ValueError("DUPLICATE_EXPERIMENT_RECORD")
            self._experiments[reference.record_id] = reference
            self._audit("HOST_CHANGED")
            self._checkpoint()
        return path

    def close(self) -> None:
        """No stop, cleanup, resource return or implicit promotion on close."""
        self._closed = True
        self.store._release_session(self)
