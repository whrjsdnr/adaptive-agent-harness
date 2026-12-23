"""One approved baseline run as a HostHarnessManager handle, not a second scheduler."""

from collections.abc import Callable
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Protocol
from uuid import UUID

from adaptive_agent_harness.contracts import AgentProfile, HostProfile, TargetProfile
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.harness import InstallationMode
from adaptive_agent_harness.contracts.managed_execution import (
    ManagedExecutionApproval,
    ManagedExecutionReceipt,
)
from adaptive_agent_harness.contracts.runtime import BaselinePlan, BaselineResult
from adaptive_agent_harness.contracts.scheduling import HarnessQueueRequest
from adaptive_agent_harness.orchestration.baseline import (
    BaselineRunner,
    ResultStore,
    Runtime,
    integrate,
)
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.runtime.docker import RuntimeFailure


class ManagedResultStore(ResultStore, Protocol):
    def require_private_directory(self) -> None: ...
    def claim_execution(self, run_id: UUID) -> None: ...
    def save_managed(self, receipt: ManagedExecutionReceipt) -> Path: ...


class ManagedBaselineHandle:
    """Explicit start/poll/stop only. No import-time work, retry, or automatic dispatch.

    The injected runtime/store remain trusted host adapters. Fake adapters in unit tests
    test coordination only; they are not evidence of real process execution.
    """

    def __init__(
        self,
        *,
        package: Path,
        approval: ManagedExecutionApproval,
        plan: BaselinePlan,
        agent: AgentProfile,
        host: HostProfile,
        target: TargetProfile,
        runtime: Runtime,
        store: ManagedResultStore,
        manager: HostHarnessManager,
        observer: Callable[[str, str], None] | None = None,
        request: HarnessQueueRequest | None = None,
    ):
        approval = ManagedExecutionApproval.model_validate_json(approval.model_dump_json())
        approval.require_current()
        if getattr(runtime, "approval", approval) != approval:
            raise ValueError("RUNTIME_APPROVAL_MISMATCH")
        plan = BaselinePlan.model_validate_json(plan.model_dump_json())
        if content_hash(plan.model_dump(mode="json")) != approval.plan_sha256:
            raise ValueError("EXECUTION_PLAN_CHANGED")
        if (
            plan.repetitions != 1
            or plan.warmups
            or plan.timeout_seconds > approval.max_run_seconds
            or plan.build_timeout_seconds > approval.max_build_seconds
        ):
            raise ValueError("MANAGED_RUN_BUDGET_EXCEEDED")
        spec, _, _ = integrate(package, approval.execution, agent, host, target, {})
        if (
            spec.installation.mode
            not in (
                (InstallationMode.NONE, InstallationMode.PREINSTALLED)
                if approval.allow_preinstalled
                else (InstallationMode.NONE,)
            )
            or spec.installation.resolved_requirements
            or spec.network.effective_network_mode != "none"
            or spec.security.read_only_rootfs_compatible.value is not True
            or spec.mounts
            or spec.environment_references
            or (spec.support_files and not approval.allow_support_files)
            or (spec.data_requirement is not None and not approval.allow_prepared_data)
            or "@sha256:" not in spec.image.reference
            or spec.security.pids_limit > approval.pids_budget
            or spec.resource_limits.cpu_cores
            > (approval.resource_budget.cpu_cores if approval.resource_budget else 1)
            or spec.resource_limits.ram_bytes
            > (approval.resource_budget.ram_bytes if approval.resource_budget else 512 * 1024**2)
        ):
            raise ValueError("MANAGED_RESTRICTED_POLICY_REQUIRED")
        generated_request = HarnessQueueRequest(
            harness_id=spec.harness_id,
            run_id=approval.run_id,
            limits=spec.resource_limits,
        )
        if request is not None and (request.harness_id, request.run_id, request.limits) != (
            generated_request.harness_id,
            generated_request.run_id,
            generated_request.limits,
        ):
            raise ValueError("RECOVERED_REQUEST_IDENTITY_MISMATCH")
        self.request = request or generated_request
        self.approval, self.plan = approval, plan
        self.package, self.agent, self.host, self.target = package, agent, host, target
        self.runtime, self.store = runtime, store
        self.store.require_private_directory()
        self.manager = manager
        self.observer = observer
        self._receipt: ManagedExecutionReceipt | None = None
        self._cancel, self._started, self._done = Event(), Event(), Event()
        self._lock, self._stop_lock = Lock(), Lock()
        self._thread: Thread | None = None
        self._name: str | None = None
        self._result: BaselineResult | None = None
        self._failure: str | None = None

    def before_start(self, name: str) -> None:
        self.approval.require_current()
        self._name = name
        queued = self.manager.status(self.request.request_id)
        if self._cancel.is_set() or queued.cancel_requested:
            raise RuntimeFailure("CANCELLED_BEFORE_START", "Host cancellation requested")
        if queued.state != "STARTING" or not queued.reservation_held:
            raise RuntimeFailure("RESERVATION_CHANGED", "Host no longer permits this start")
        if self.observer is not None:
            self.observer("BEFORE_PROCESS_START", name)

    def started(self, name: str) -> None:
        self._started.set()
        if self.observer is not None:
            self.observer("PROCESS_STARTED", name)
        if self._cancel.is_set():
            self.runtime.stop(name)

    def _work(self) -> None:
        try:
            (self._result,) = BaselineRunner(self.runtime, self.store, lifecycle=self).run(
                self.package,
                approval=self.approval.execution,
                agent=self.agent,
                host=self.host,
                target=self.target,
                plan=self.plan,
                run_id=self.approval.run_id,
                max_total_seconds=self.plan.build_timeout_seconds + self.plan.timeout_seconds + 10,
            )
            receipt = self._make_receipt()
            self.store.save_managed(receipt)
            self._receipt = receipt
        except Exception as exc:
            # No arbitrary exception/Tool/environment strings in public status.
            self._failure = type(exc).__name__
        finally:
            self._done.set()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None or self._cancel.is_set():
                raise ValueError("EXECUTION_ALREADY_USED")
            self.approval.require_current()
            observed = self.manager.observe_request(self.request.request_id)
            if (
                observed.queue.request != self.request
                or observed.queue.state != "STARTING"
                or not observed.queue.reservation_held
            ):
                raise ValueError("HOST_RESERVATION_REQUIRED")
            self.store.claim_execution(self.approval.run_id)
            self._thread = Thread(target=self._work, name=f"aah-{self.approval.run_id}")
            self._thread.start()
        # Host reservation remains held throughout package verification/build/start.
        while not self._started.wait(0.02):
            if self._done.is_set():
                raise RuntimeFailure("START_FAILED", "No confirmed Agent process start")

    def stop(self) -> bool:
        """Return True only after all host work and container cleanup are confirmed."""
        with self._stop_lock:
            self._cancel.set()
            if self._thread is None:
                return True
            deadline = self.plan.build_timeout_seconds + self.plan.timeout_seconds + 30
            # Cancelling during build cannot release resources while a later start is possible.
            if not self._done.is_set():
                if self._started.is_set() and self._name is not None:
                    try:
                        self.runtime.stop(self._name)
                    except RuntimeFailure:
                        return False
                self._thread.join(timeout=deadline)
            return self._safe_terminal()

    def _safe_terminal(self) -> bool:
        if not self._done.is_set() or self._result is None or self._receipt is None:
            return False
        r = self._result.runtime
        return not r.cleanup_errors and (
            r.cleanup_verified or (not r.execution_started and r.container_id is None)
        )

    def receipt(self) -> ManagedExecutionReceipt | None:
        return self._receipt if self._done.is_set() else None

    def _make_receipt(self) -> ManagedExecutionReceipt:
        return ManagedExecutionReceipt(
            run_id=self.request.run_id,
            harness_id=self.request.harness_id,
            approval_sha256=content_hash(self.approval.model_dump(mode="json")),
            approval=self.approval,
            result_sha256=content_hash(self._result.model_dump(mode="json")),
            result=self._result,
            audit=("RESERVED", "START_CONFIRMED", "RESULT_STORED")
            if self._result.runtime.execution_started
            else ("RESERVED", "RESULT_STORED"),
        )

    def health(self) -> str:
        if self._done.is_set():
            return "TERMINATED" if self._safe_terminal() else "UNKNOWN"
        if not self._started.is_set() or self._name is None:
            return "UNKNOWN"
        try:
            return (
                "RUNNING"
                if self.runtime.inspect(self._name)["State"].get("Running") is True
                else "UNKNOWN"
            )
        except (RuntimeFailure, KeyError, ValueError):
            return "UNKNOWN"

    @property
    def error_code(self) -> str | None:
        """Stable public failure code without arbitrary exception/log contents."""
        if not self._done.is_set():
            return None
        if self._failure is not None:
            return "EXECUTION_RECORD_FAILED"
        return self._result.runtime.error_code if self._result is not None else None

    def reconcile(self, manager: HostHarnessManager) -> ManagedExecutionReceipt | None:
        """Explicit trusted observation; report arrival never invokes this method."""
        if manager is not self.manager:
            raise ValueError("HOST_MANAGER_BINDING_MISMATCH")
        receipt = self.receipt()
        if receipt is None:
            if self._done.is_set():
                manager.mark_unknown(self.request.run_id)
            return None
        record = receipt.result.runtime
        current = manager.status(self.request.request_id)
        if not self._safe_terminal() or not record.termination_confirmed:
            manager.mark_unknown(self.request.run_id)
        if current.state == "RUNNING" and self._safe_terminal() and record.termination_confirmed:
            if record.timed_out and record.exit_code.value == 0:
                # A cooperative timeout shutdown can exit zero; retain that real exit
                # code in the receipt, but do not call the interrupted run COMPLETED.
                manager.cancel(self.request.request_id)
            else:
                manager.finish(self.request.run_id, exit_code=record.exit_code.value)
        return receipt
