"""Single-host FIFO and validation boundary; injected runtimes retain execution authority."""

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from threading import RLock
from typing import Protocol
from uuid import UUID

from adaptive_agent_harness.contracts import AgentProfile, HostProfile, TargetProfile
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import (
    EnvironmentFailure,
    EnvironmentFailureKind,
    EnvironmentRepair,
    ValidationStage,
)
from adaptive_agent_harness.contracts.equivalence import EquivalenceComparison
from adaptive_agent_harness.contracts.profiles import ExecutionMode, ResourceLimits
from adaptive_agent_harness.contracts.scheduling import (
    HarnessQueueRequest,
    HarnessQueueSnapshot,
    HarnessQueueTransition,
    HostReservationSnapshot,
    HostResourceAvailability,
)
from adaptive_agent_harness.contracts.scheduling import (
    HarnessQueueState as Q,
)


def select_backend(
    agent: AgentProfile,
    host: HostProfile,
    target: TargetProfile,
    *,
    permitted: tuple[ExecutionMode, ...],
    native_sandbox_available: bool = False,
) -> tuple[ExecutionMode | None, str]:
    if agent.requirements.cuda_required.value is True and host.deployment.cuda.value is not True:
        return None, "UNKNOWN_CUDA_SUPPORT"
    for name, required in (
        ("cpu_cores", agent.requirements.min_cpu_cores.value),
        ("ram_bytes", agent.requirements.min_ram_bytes.value),
    ):
        capacity = getattr(host.hardware.resources, name).value
        target_capacity = getattr(target.hardware.resources, name).value
        limit = getattr(target.simulated_limits, name) if target.simulated_limits else None
        if required is not None and (
            capacity is None
            or target_capacity is None
            or required > min(capacity, target_capacity, limit or capacity)
        ):
            return None, "INSUFFICIENT_OR_UNKNOWN_RESOURCE_CAPACITY"
    if (
        agent.requirements.gpu_required.value is True
        and host.hardware.gpu_present.value is not True
    ):
        return None, "UNKNOWN_GPU_SUPPORT"
    if target.hardware.platform.architecture.value != host.hardware.platform.architecture.value:
        return None, "CROSS_EXECUTION_UNSUPPORTED"
    if target.hardware.platform.os.value != "Linux" or host.hardware.platform.os.value != "Linux":
        return None, "LINUX_BACKEND_REQUIRED"
    if host.hardware.platform.architecture.value is None:
        return None, "UNKNOWN_ARCHITECTURE"
    requested = agent.requirements.execution_mode.value
    if (
        ExecutionMode.DOCKER in permitted
        and host.deployment.docker.value is True
        and target.deployment.docker.value is True
        and requested in (None, ExecutionMode.DOCKER, ExecutionMode.PYTHON)
    ):
        return ExecutionMode.DOCKER, "CONTAINER_POLICY_AVAILABLE"
    if (
        ExecutionMode.PYTHON in permitted
        and host.deployment.python.value is True
        and target.deployment.python.value is True
        and native_sandbox_available
        and requested in (None, ExecutionMode.PYTHON)
    ):
        return ExecutionMode.PYTHON, "NATIVE_REQUIRES_INJECTED_SANDBOX"
    return None, "UNKNOWN_OR_UNAPPROVED_RUNTIME"


class HarnessHandle(Protocol):
    """Injected, already-authorized runtime; Manager never creates commands."""

    def start(self) -> None: ...
    def stop(self) -> bool: ...


@dataclass(frozen=True)
class HostHarnessState:
    run_id: UUID
    state: str
    limits: ResourceLimits
    error_code: str | None = None
    exit_code: int | None = None


@dataclass(frozen=True)
class HostRequestObservation:
    """Atomic read-only view; reporting cannot acknowledge process termination."""

    queue: HarnessQueueSnapshot
    runtime: HostHarnessState | None
    stop_in_progress: bool


class HostHarnessManager:
    def __init__(
        self,
        capacity: ResourceLimits,
        *,
        max_concurrent: int = 1,
        availability: HostResourceAvailability | None = None,
        host_profile: HostProfile | None = None,
        max_queue_size: int = 64,
        max_retained_requests: int = 1024,
        allow_priority: bool = False,
    ):
        capacity = ResourceLimits.model_validate_json(capacity.model_dump_json())
        if type(allow_priority) is not bool:
            raise ValueError("INVALID_PRIORITY_POLICY")
        self.allow_priority = allow_priority
        if (
            capacity.cpu_cores is None
            or capacity.ram_bytes is None
            or type(max_concurrent) is not int
            or not 1 <= max_concurrent <= 32
        ):
            raise ValueError("EXPLICIT_HOST_BUDGET_REQUIRED")
        if (
            type(max_queue_size) is not int
            or type(max_retained_requests) is not int
            or not 1 <= max_queue_size <= 256
            or not max_queue_size <= max_retained_requests <= 10000
        ):
            raise ValueError("INVALID_HOST_QUEUE_LIMIT")
        self._host = (
            HostProfile.model_validate_json(host_profile.model_dump_json())
            if host_profile
            else None
        )
        if self._host and any(
            getattr(self._host.hardware.resources, field).value is not None
            and getattr(capacity, field) > getattr(self._host.hardware.resources, field).value
            for field in ("cpu_cores", "ram_bytes")
        ):
            raise ValueError("HOST_BUDGET_EXCEEDS_PROFILE")
        self.capacity = capacity
        self.max_concurrent = max_concurrent
        self.max_queue_size, self.max_retained_requests = max_queue_size, max_retained_requests
        self._availability_enforced = availability is not None or host_profile is not None
        self._availability = HostResourceAvailability()
        self._states = {}
        self._handles = {}
        self._reservations = {}
        self._requests = {}
        self._by_run = {}
        self._queue = deque()
        self._queue_handles = {}
        self._stopping = set()
        self._pending_exits = {}
        # Optional persistence barrier, bound only by a trusted orchestration session.
        # No execution authority is granted by a successful checkpoint.
        self._checkpoint = None
        self._persistence_guard = None
        self._lock = RLock()
        if availability is not None:
            self.update_availability(availability)

    def update_availability(self, availability: HostResourceAvailability) -> None:
        if self._persistence_guard is not None:
            self._persistence_guard()
        availability = HostResourceAvailability.model_validate_json(availability.model_dump_json())
        with self._lock:
            if self._host and any(
                getattr(availability, field).value is not None
                and getattr(self._host.hardware.resources, field).value is not None
                and getattr(availability, field).value
                > getattr(self._host.hardware.resources, field).value
                for field in ("cpu_cores", "ram_bytes")
            ):
                raise ValueError("AVAILABILITY_EXCEEDS_HOST_PROFILE")
            self._availability = availability
            self._availability_enforced = True

    def _pool(self):
        cpu, ram = self._availability.cpu_cores.value, self._availability.ram_bytes.value
        if self._host:
            if self._host.hardware.resources.cpu_cores.value is None:
                cpu = None
            if self._host.hardware.resources.ram_bytes.value is None:
                ram = None
        return (
            min(Decimal(str(cpu)), Decimal(str(self.capacity.cpu_cores)))
            if cpu is not None
            else None,
            min(ram, self.capacity.ram_bytes) if ram is not None else None,
        )

    def _used(self):
        return (
            sum(
                (Decimal(str(limits.cpu_cores)) for limits in self._reservations.values()),
                Decimal(0),
            ),
            sum(limits.ram_bytes for limits in self._reservations.values()),
        )

    def _admission_error(self, limits=None, *, require_availability=True):
        cpu, ram = (
            self._pool()
            if require_availability
            else (Decimal(str(self.capacity.cpu_cores)), self.capacity.ram_bytes)
        )
        if cpu is None or ram is None:
            return (
                "HOST_PROFILE_RESOURCE_UNKNOWN"
                if self._host
                and any(
                    getattr(self._host.hardware.resources, f).value is None
                    for f in ("cpu_cores", "ram_bytes")
                )
                else "RESOURCE_AVAILABILITY_UNKNOWN"
            )
        used_cpu, used_ram = self._used()
        add_cpu = Decimal(str(limits.cpu_cores)) if limits else Decimal(0)
        add_ram = limits.ram_bytes if limits else 0
        if (
            len(self._reservations) + (1 if limits else 0) > self.max_concurrent
            or used_cpu + add_cpu > cpu
            or used_ram + add_ram > ram
        ):
            return "RESOURCE_WAIT"
        return None

    def resource_snapshot(self) -> HostReservationSnapshot:
        with self._lock:
            cpu, ram = self._pool()
            used_cpu, used_ram = self._used()
            return HostReservationSnapshot(
                configured_capacity=self.capacity,
                host_profile_sha256=content_hash(self._host.model_dump(mode="json"))
                if self._host
                else None,
                availability=self._availability,
                reservations=dict(self._reservations),
                reserved_cpu_cores=float(used_cpu),
                reserved_ram_bytes=used_ram,
                remaining_cpu_cores=float(max(Decimal(0), cpu - used_cpu))
                if cpu is not None
                else None,
                remaining_ram_bytes=max(0, ram - used_ram) if ram is not None else None,
                max_concurrent=self.max_concurrent,
            )

    def _update_request(self, request_id, **updates):
        before = self._requests[request_id]
        if updates.get("state", before.state) != before.state:
            updates["transitions"] = before.transitions + (
                HarnessQueueTransition(previous=before.state, state=updates["state"]),
            )
        updated = HarnessQueueSnapshot.model_validate({**before.model_dump(), **updates})
        self._requests[request_id] = updated
        return updated

    def submit(self, request: HarnessQueueRequest, handle: HarnessHandle) -> HarnessQueueSnapshot:
        if self._persistence_guard is not None:
            self._persistence_guard()
        request = HarnessQueueRequest.model_validate_json(request.model_dump_json())
        if request.priority and not self.allow_priority:
            raise ValueError("PRIORITY_POLICY_NOT_ENABLED")
        if not callable(getattr(handle, "start", None)) or not callable(
            getattr(handle, "stop", None)
        ):
            raise ValueError("APPROVED_RUNTIME_HANDLE_REQUIRED")
        with self._lock:
            if (
                request.request_id in self._requests
                or request.run_id in self._by_run
                or request.run_id in self._states
            ):
                raise ValueError("DUPLICATE_HARNESS_REQUEST")
            if (
                request.limits.cpu_cores > self.capacity.cpu_cores
                or request.limits.ram_bytes > self.capacity.ram_bytes
            ):
                raise ValueError("RESOURCE_UNSATISFIABLE")
            if (
                sum(s.state in (Q.QUEUED, Q.RESERVED, Q.STARTING) for s in self._requests.values())
                >= self.max_queue_size
            ):
                raise ValueError("HARNESS_QUEUE_FULL")
            if len(self._requests) >= self.max_retained_requests:
                raise ValueError("HARNESS_HISTORY_LIMIT")
            state = HarnessQueueSnapshot(
                request=request,
                sequence=len(self._requests) + 1,
                state=Q.QUEUED,
                transitions=(HarnessQueueTransition(previous=None, state=Q.QUEUED),),
            )
            self._requests[request.request_id] = state
            self._availability_enforced = (
                True  # Queue use cannot fall back to legacy budget-only admission.
            )
            self._by_run[request.run_id] = request.request_id
            self._queue_handles[request.request_id] = handle
            self._queue.append(request.request_id)
            # Explicit bounded priority, FIFO within a priority. Never preempt
            # an existing reservation; defaults preserve historical FIFO bytes.
            self._queue = deque(
                sorted(
                    self._queue,
                    key=lambda key: (
                        -self._requests[key].request.priority,
                        self._requests[key].sequence,
                    ),
                )
            )
            return state

    def status(self, request_id: UUID) -> HarnessQueueSnapshot:
        with self._lock:
            return self._requests[request_id]

    def bind_queued_handle(self, request_id: UUID, handle: HarnessHandle) -> None:
        """Rebind only an unstarted FIFO request after its facade revalidates approval."""
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            if self._requests[request_id].state != Q.QUEUED:
                raise ValueError("UNSTARTED_QUEUED_REQUEST_REQUIRED")
            self._queue_handles[request_id] = handle

    def observe_request(self, request_id: UUID) -> HostRequestObservation:
        with self._lock:
            queue = self._requests[request_id]
            return HostRequestObservation(
                queue=queue,
                runtime=self._states.get(queue.request.run_id),
                stop_in_progress=queue.request.run_id in self._stopping,
            )

    def requests(self) -> tuple[HarnessQueueSnapshot, ...]:
        with self._lock:
            return tuple(self._requests.values())

    def queue(self) -> tuple[HarnessQueueSnapshot, ...]:
        with self._lock:
            return tuple(self._requests[key] for key in self._queue)

    def reserve_next(self) -> HarnessQueueSnapshot | None:
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            if not self._queue or any(
                s.state in (Q.RESERVED, Q.STARTING) for s in self._requests.values()
            ):
                return None
            request_id = self._queue[0]
            request = self._requests[request_id].request
            error = self._admission_error(request.limits)
            if error:
                self._update_request(request_id, error_code=error)
                return None
            self._queue.popleft()
            self._reservations[request.run_id] = request.limits
            return self._update_request(
                request_id, state=Q.RESERVED, reservation_held=True, error_code=None
            )

    def start_reserved(self, request_id: UUID) -> HarnessQueueSnapshot:
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            state = self._requests[request_id]
            if state.state != Q.RESERVED:
                raise ValueError("HARNESS_REQUEST_NOT_RESERVED")
            handle = self._queue_handles[request_id]
        try:
            self._launch(state.request.run_id, state.request.limits, handle, request_id=request_id)
        except Exception:
            with self._lock:
                current = self._requests[request_id]
                if current.state != Q.CANCELLED and current.error_code != "START_FAILED":
                    raise
        return self.status(request_id)

    def dispatch_next(self) -> HarnessQueueSnapshot | None:
        state = self.reserve_next()
        return self.start_reserved(state.request.request_id) if state else None

    def cancel(self, request_id: UUID) -> HarnessQueueSnapshot:
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            state = self._requests[request_id]
            if state.state in (Q.COMPLETED, Q.FAILED, Q.CANCELLED) or state.cancel_requested:
                return state
            if state.state in (Q.QUEUED, Q.RESERVED):
                if state.state == Q.QUEUED:
                    self._queue.remove(request_id)
                self._reservations.pop(state.request.run_id, None)
                self._queue_handles.pop(request_id, None)
                return self._update_request(
                    request_id, state=Q.CANCELLED, cancel_requested=True, reservation_held=False
                )
            self._update_request(request_id, cancel_requested=True)
            runtime = self._states.get(state.request.run_id)
            if runtime is None or runtime.state == "STARTING":
                return self._requests[
                    request_id
                ]  # Defer stop until the committed start attempt returns.
        self._stop_if_active(state.request.run_id)
        return self.status(request_id)

    def list(self) -> tuple[HostHarnessState, ...]:
        with self._lock:
            return tuple(self._states.values())

    def start(
        self, run_id: UUID, limits: ResourceLimits, handle: HarnessHandle
    ) -> HostHarnessState:
        return self._launch(run_id, limits, handle)

    def _launch(self, run_id, limits, handle, *, request_id=None):
        if self._persistence_guard is not None:
            self._persistence_guard()
        limits = ResourceLimits.model_validate_json(limits.model_dump_json())
        if limits.cpu_cores is None or limits.ram_bytes is None:
            raise ValueError("EXPLICIT_RUN_BUDGET_REQUIRED")
        with self._lock:
            if run_id in self._states:
                raise ValueError("DUPLICATE_HARNESS_RUN")
            if request_id is not None:
                queued = self._requests[request_id]
                if queued.state != Q.RESERVED or queued.request.run_id != run_id:
                    raise ValueError("HARNESS_REQUEST_NOT_RESERVED")
                error = self._admission_error()
                if error:
                    self._update_request(request_id, error_code=error)
                    raise ValueError(error)
                self._update_request(
                    request_id, state=Q.STARTING, termination="UNCONFIRMED", error_code=None
                )
            else:
                if (
                    run_id in self._by_run
                    or self._queue
                    or any(s.state in (Q.RESERVED, Q.STARTING) for s in self._requests.values())
                ):
                    raise ValueError("FIFO_REQUESTS_PENDING")
                if self._admission_error(limits, require_availability=self._availability_enforced):
                    raise ValueError("HOST_RESOURCE_BUDGET_EXCEEDED")
                self._reservations[run_id] = limits
            self._states[run_id] = HostHarnessState(run_id, "STARTING", limits)
            self._handles[run_id] = handle
        try:
            if self._checkpoint is not None:
                self._checkpoint("BEFORE_START")
            handle.start()
        except BaseException:
            # A partial start is possible. Reuse the confirmed-stop API before releasing resources.
            with self._lock:
                pending_exit = self._pending_exits.pop(run_id, None)
                self._states[run_id] = HostHarnessState(
                    run_id, "UNKNOWN", limits, "START_FAILED", pending_exit
                )
                if request_id is not None:
                    self._update_request(request_id, error_code="START_FAILED")
            self._stop_if_active(run_id)
            raise
        with self._lock:
            self._states[run_id] = HostHarnessState(run_id, "RUNNING", limits)
            cancel = False
            if request_id is not None:
                queued = self._update_request(request_id, state=Q.RUNNING)
                cancel = queued.cancel_requested
            pending_exit = self._pending_exits.pop(run_id, None)
            if pending_exit is not None:
                # A trusted observer can notify exit before start() returns. Do not release early.
                return self.finish(run_id, exit_code=pending_exit)
        if cancel:
            self._stop_if_active(run_id)
        with self._lock:
            return self._states[run_id]

    def _stop_if_active(self, run_id):
        try:
            return self.stop(run_id)
        except ValueError:
            with self._lock:
                if self._states[run_id].state in ("STOPPED", "FINISHED", "FAILED"):
                    return self._states[run_id]
            raise

    def _finalize_request(self, run_id, *, failed=False, exit_code=None, error_code=None):
        self._reservations.pop(run_id, None)
        self._handles.pop(run_id, None)
        request_id = self._by_run.get(run_id)
        if request_id is not None:
            state = self._requests[request_id]
            self._queue_handles.pop(request_id, None)
            self._update_request(
                request_id,
                state=Q.CANCELLED
                if state.cancel_requested
                else Q.FAILED
                if failed
                else Q.COMPLETED,
                reservation_held=False,
                termination="CONFIRMED",
                exit_code=exit_code,
                error_code=error_code,
            )

    def stop(self, run_id: UUID) -> HostHarnessState:
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            state = self._states[run_id]
            if state.state not in ("RUNNING", "UNKNOWN"):
                raise ValueError("HARNESS_ALREADY_STOPPED")
            if run_id in self._stopping:
                return state
            self._stopping.add(run_id)
            handle = self._handles[run_id]
            request_id = self._by_run.get(run_id)
            if request_id is not None and state.error_code != "START_FAILED":
                self._update_request(request_id, cancel_requested=True)
        interrupted = None
        try:
            if self._checkpoint is not None:
                self._checkpoint("BEFORE_STOP")
            stopped = handle.stop() is True
        except BaseException as failure:
            stopped = False
            if not isinstance(failure, Exception):
                interrupted = failure
        with self._lock:
            self._stopping.remove(run_id)
            if self._states[run_id].state in ("STOPPED", "FINISHED", "FAILED"):
                if interrupted is not None:
                    raise interrupted
                return self._states[
                    run_id
                ]  # finish() won the race; never release or finalize twice.
            start_failed = state.error_code == "START_FAILED"
            state = HostHarnessState(
                run_id,
                ("FAILED" if start_failed else "STOPPED") if stopped else "UNKNOWN",
                state.limits,
                "START_FAILED" if start_failed else None if stopped else "STOP_UNCONFIRMED",
                exit_code=state.exit_code,
            )
            self._states[run_id] = state
            if stopped:
                self._finalize_request(run_id, failed=start_failed, error_code=state.error_code)
            elif request_id is not None:
                self._update_request(request_id, error_code=state.error_code)
            if interrupted is not None:
                raise interrupted
            return state

    def mark_unknown(self, run_id: UUID) -> HostHarnessState:
        """Trusted runtime observation lost; preserve the reservation and queue position."""
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            state = self._states[run_id]
            if state.state in ("RUNNING", "UNKNOWN"):
                state = HostHarnessState(
                    run_id, "UNKNOWN", state.limits, "RUNTIME_UNCONFIRMED", state.exit_code
                )
                self._states[run_id] = state
            return state

    def reconnect(
        self, request_id: UUID, handle: HarnessHandle, *, running: bool = True
    ) -> HostHarnessState:
        """Trusted observer reattaches an existing process; never calls start()."""
        if self._persistence_guard is not None:
            self._persistence_guard()
        with self._lock:
            request = self._requests[request_id]
            run_id = request.request.run_id
            state = self._states.get(run_id)
            if (
                state is None
                or state.state != "UNKNOWN"
                or request.state not in (Q.STARTING, Q.RUNNING)
                or run_id not in self._reservations
            ):
                raise ValueError("RECOVERED_RESERVATION_REQUIRED")
            self._handles[run_id] = handle
            self._queue_handles[request_id] = handle
            self._states[run_id] = HostHarnessState(
                run_id, "RUNNING" if running else "UNKNOWN", state.limits
            )
            if running and request.state == Q.STARTING:
                self._update_request(request_id, state=Q.RUNNING)
            return self._states[run_id]

    def finish(self, run_id: UUID, *, exit_code: int) -> HostHarnessState:
        """Called only after the injected runtime confirms process/container termination."""
        if self._persistence_guard is not None:
            self._persistence_guard()
        if type(exit_code) is not int:
            raise ValueError("CONFIRMED_EXIT_CODE_REQUIRED")
        with self._lock:
            state = self._states[run_id]
            if state.state == "STARTING":
                previous = self._pending_exits.get(run_id)
                if previous is not None and previous != exit_code:
                    raise ValueError("CONFLICTING_START_EXIT_NOTIFICATION")
                self._pending_exits[run_id] = exit_code
                self._states[run_id] = HostHarnessState(
                    run_id, "STARTING", state.limits, exit_code=exit_code
                )
                if run_id in self._by_run:
                    self._update_request(self._by_run[run_id], exit_code=exit_code)
                return self._states[run_id]
            if state.state != "RUNNING" and not (
                state.state == "UNKNOWN" and run_id in self._by_run
            ):
                raise ValueError("HARNESS_NOT_RUNNING")
            start_failed = state.error_code == "START_FAILED"
            state = HostHarnessState(
                run_id,
                "FINISHED" if exit_code == 0 and not start_failed else "FAILED",
                state.limits,
                error_code="START_FAILED" if start_failed else None,
                exit_code=exit_code,
            )
            self._states[run_id] = state
            self._finalize_request(
                run_id,
                failed=exit_code != 0 or start_failed,
                exit_code=exit_code,
                error_code=state.error_code,
            )
            return state


class EnvironmentValidationGate:
    def __init__(self, specification_sha256: str, *, equivalence_plan_sha256: str | None = None):
        self.specification_sha256 = specification_sha256
        self.equivalence_plan_sha256 = equivalence_plan_sha256
        self._records = {}

    def record(
        self, stage: ValidationStage, *, passed: bool, run_id: UUID, evidence_sha256: str
    ) -> None:
        from pydantic import TypeAdapter

        from adaptive_agent_harness.contracts.base import SHA256

        TypeAdapter(SHA256).validate_python(evidence_sha256)
        if stage == ValidationStage.EQUIVALENCE:
            raise ValueError("EXPLICIT_EQUIVALENCE_COMPARISON_REQUIRED")
        self._record(stage, passed, run_id, evidence_sha256)

    def _record(self, stage, passed, run_id, evidence):
        if type(passed) is not bool:
            raise ValueError("BOOLEAN_VALIDATION_RESULT_REQUIRED")
        sequence = list(ValidationStage)
        prior = sequence[: sequence.index(stage)]
        if stage in self._records or any(not self._records.get(p, {}).get("passed") for p in prior):
            raise ValueError("PRIOR_VALIDATION_REQUIRED_OR_STAGE_ALREADY_RECORDED")
        self._records[stage] = {
            "passed": passed,
            "run_id": str(run_id),
            "evidence_sha256": evidence,
        }

    def record_equivalence(self, comparison: EquivalenceComparison) -> None:
        comparison = EquivalenceComparison.model_validate_json(comparison.model_dump_json())
        if comparison.plan_sha256 != self.equivalence_plan_sha256:
            raise ValueError("EQUIVALENCE_PLAN_BINDING_MISMATCH")
        self._record(
            ValidationStage.EQUIVALENCE,
            comparison.status == "VERIFIED" and comparison.optimization_eligible,
            comparison.run_ids[1],
            content_hash(comparison.model_dump(mode="json")),
        )

    def snapshot(self) -> dict:
        return {
            "specification_sha256": self.specification_sha256,
            "records": {k.value: dict(v) for k, v in self._records.items()},
        }


def suggest_environment_repairs(failure: EnvironmentFailure) -> tuple[EnvironmentRepair, ...]:
    """Evidence-classified recovery proposals, never Agent-type prescriptions or automatic patches."""
    failure = EnvironmentFailure.model_validate_json(failure.model_dump_json())
    fields = {
        EnvironmentFailureKind.DEPENDENCY: "dependencies",
        EnvironmentFailureKind.FILESYSTEM: "private_cache",
        EnvironmentFailureKind.RESOURCE: "resource_limits",
        EnvironmentFailureKind.INTEGRATION: "data_binding",
        EnvironmentFailureKind.RUNTIME: "runtime_configuration",
    }
    field = fields.get(failure.kind, "investigation")
    return (
        EnvironmentRepair(
            failure=failure,
            field=field,
            reason="Investigate the recorded failure and validate a new environment; do not alter Agent source or security permissions",
            validation_required=(
                "Preserve source/model/policy hashes",
                "Imports then model/runtime/quality gates",
                "Keep previous validated environment; no automatic activation",
            ),
        ),
    )
