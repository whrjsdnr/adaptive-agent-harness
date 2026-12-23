"""Bounded audit delivery and independent host observation for a single build."""

import errno
import hashlib
import json
import time
from collections.abc import Callable
from queue import Empty, Full, Queue
from threading import Condition, Event, Lock, Thread
from uuid import uuid4

from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeDirectABIWatchdogPolicy,
    BridgeGoalWatchdogPolicy,
    BuildHostSample,
    BuildKitWatchdogPolicy,
    CameraMemoryPolicy,
    DevTestAuditDurabilityPolicy,
    DevTestBuildKitWatchdogPolicy,
    DockerLoadMemoryPolicy,
    ResearchRecoveryWatchdogPolicy,
)
from adaptive_agent_harness.runtime.buildkit_watchdog import pressure_violation


class BuildPressureGuard:
    """Monotonic, sampled low-memory duration; all other violations remain immediate."""

    def __init__(self, policy: BuildKitWatchdogPolicy, load_policy=None, *, camera_policy=None):
        if load_policy is not None and not isinstance(policy, BridgeGoalWatchdogPolicy):
            raise ValueError("LOAD_MEMORY_POLICY_REQUIRES_PERSONAL_BRIDGE_GOAL")
        if camera_policy is not None and (
            load_policy is not None or not isinstance(policy, BridgeDirectABIWatchdogPolicy)
        ):
            raise ValueError("CAMERA_MEMORY_POLICY_REQUIRES_PERSONAL_CAMERA_ONLY")
        self.camera_policy = (
            CameraMemoryPolicy.model_validate(camera_policy) if camera_policy is not None else None
        )
        self.policy = policy
        self.low_since = None
        self.load_policy = (
            self.camera_policy
            if self.camera_policy is not None
            else DockerLoadMemoryPolicy.model_validate(load_policy)
            if load_policy is not None
            else None
        )
        self.load_active = False
        self.load_since = self.last_load_sample = None
        self.load_samples = 0
        self.load_warning = None

    def set_load_active(self, active: bool):
        self.load_active = active
        self.load_since = self.last_load_sample = None
        self.load_samples = 0
        self.load_warning = None

    def set_camera_active(self, active: bool):
        if self.camera_policy is None:
            raise ValueError("CAMERA_MEMORY_APPROVAL_POLICY_REQUIRED")
        self.set_load_active(active)

    def evaluate(
        self, sample: BuildHostSample, baseline: BuildHostSample, now: float
    ) -> str | None:
        checked = sample
        self.load_warning = None
        if self.load_active and self.load_policy is not None:
            prefix = "HOST_CAMERA" if self.camera_policy is not None else "HOST_LOAD"
            p = self.load_policy
            # Suppress only the full PSI decision. Recheck OOM, some PSI, RAM,
            # Swap, identity, CPU and disk independently on every sample.
            checked = sample.model_copy(update={"memory_full_avg10": 0.0})
            reason = pressure_violation(checked, baseline, self.policy)
            if reason:
                return reason
            if self.last_load_sample is not None and (
                now <= self.last_load_sample or now - self.last_load_sample > p.maximum_gap_seconds
            ):
                return prefix + "_OBSERVATION_GAP"
            self.last_load_sample = now
            if sample.memory_full_avg10 >= p.full_emergency_percent:
                return prefix + "_MEMORY_EMERGENCY"
            if sample.memory_full_avg10 > p.full_warning_percent:
                if self.load_since is None:
                    self.load_since = now
                self.load_samples += 1
                duration = now - self.load_since
                self.load_warning = {
                    "full_percent": sample.memory_full_avg10,
                    "seconds": duration,
                    "samples": self.load_samples,
                }
                if duration >= p.sustained_seconds and self.load_samples >= p.minimum_samples:
                    return prefix + "_MEMORY_SUSTAINED"
            else:
                self.load_since = None
                self.load_samples = 0
        reason = pressure_violation(checked, baseline, self.policy)
        if reason or not isinstance(self.policy, DevTestBuildKitWatchdogPolicy):
            return reason
        if sample.available_bytes >= self.policy.minimum_available_bytes:
            self.low_since = None
        else:
            if self.low_since is None:
                self.low_since = now
            if now - self.low_since >= self.policy.low_memory_seconds:
                return "HOST_MEMORY_LOW_SUSTAINED"
        return None


class QueuedBuildAudit:
    def __init__(
        self,
        sink: Callable[[dict], None],
        policy: BuildKitWatchdogPolicy,
        *,
        clock=time.monotonic,
        batch_sink: Callable[[list[dict]], dict] | None = None,
        recover_accepted_on_failure: bool = False,
        batch_window_seconds: float = 0,
        finish_storage: Callable[[], dict] | None = None,
        durability_policy: DevTestAuditDurabilityPolicy | None = None,
    ):
        self.sink, self.policy, self.clock = sink, policy, clock
        self.batch_sink = batch_sink
        self.recover_accepted_on_failure = recover_accepted_on_failure
        if not 0 <= batch_window_seconds <= 1:
            raise ValueError("AUDIT_BATCH_WINDOW_INVALID")
        self.batch_window_seconds = batch_window_seconds
        self.finish_storage = finish_storage
        if durability_policy is not None and not isinstance(
            policy,
            (
                ResearchRecoveryWatchdogPolicy,
                BridgeGoalWatchdogPolicy,
                BridgeDirectABIWatchdogPolicy,
            ),
        ):
            raise ValueError("DURABILITY_POLICY_REQUIRES_PERSONAL_RESEARCH_DEV_TEST")
        self.durability_policy = durability_policy
        self.storage_finalization = None
        self.finalizing = False
        self.instance_id = uuid4().hex
        self.event_ids = set()
        self.queue = Queue(maxsize=policy.audit_queue_capacity)
        self.stop = Event()
        self.lock = Lock()
        self.progress = Condition(self.lock)
        self.durable_at = {}
        self.undurable_events = {}
        self.delayed_operational_ids = set()
        self.busy_class = None
        self.operational_delay_observed = False
        self.recovered_operational_batches = 0
        self.error = None
        self.enqueued = self.written = self.rejected = 0
        self.acknowledged_within_budget = self.late_committed = 0
        self.post_commit_failed = 0
        self.failed_records = []
        self.busy_since = None
        self.last_progress = clock()
        self.timings = []
        self.timing_batches = 0
        self.slowest_timing = None
        # At most 16,384 accepted events/batches; retain scalar spans for exact
        # whole-run quantiles without retaining unbounded transaction payloads.
        self.storage_latency = {"commit": [], "begin_immediate": []}
        self.thread = Thread(target=self._run, name="build-audit-writer", daemon=True)

    def start(self) -> None:
        # A session-open Critical gate may start this same Writer before sampling.
        if self.thread.ident is None:
            self.thread.start()

    def submit(self, event: dict) -> bool:
        with self.lock:
            if self.error or self.stop.is_set():
                self.rejected += 1
                return False
            if self.enqueued >= 16384:
                self.error = "AUDIT_EVENT_LIMIT"
                self.rejected += 1
                return False
            event = dict(event)
            if self.durability_policy is not None:
                event["audit_class"] = self.durability_policy.audit_class(event.get("kind", ""))
                try:
                    raw = json.dumps(event, allow_nan=False)
                    if len(raw.encode()) > self.policy.audit_record_maximum_bytes:
                        raise ValueError("AUDIT_RECORD_TOO_LARGE")
                    event = json.loads(raw)  # freeze nested caller-owned values before acceptance
                except (ValueError, TypeError):
                    self.error = self.error or "AUDIT_RECORD_INVALID_OR_TOO_LARGE"
                    self.rejected += 1
                    return False
            key = event.get("audit_event_id", f"{self.instance_id}:{self.enqueued + 1}")
            if not isinstance(key, str) or not 0 < len(key) <= 128 or key in self.event_ids:
                self.error = self.error or "AUDIT_DUPLICATE_OR_INVALID_EVENT_ID"
                self.rejected += 1
                return False
            event["audit_event_id"] = key
            try:
                if self.enqueued == self.written and self.busy_since is None:
                    self.last_progress = self.clock()
                self.queue.put_nowait((self.clock(), event))
            except Full:
                self.error = "AUDIT_QUEUE_OVERFLOW"
                self.rejected += 1
                if self.durability_policy is not None:
                    self.failed_records.append(event)
                return False
            self.enqueued += 1
            if self.durability_policy is not None:
                self.undurable_events[key] = event
            self.event_ids.add(key)
            return True

    def commit_barrier(self, event: dict, *, deadline: float) -> dict:
        """Strict-policy acknowledgement of an actual COMMIT, not queue acceptance.

        The single FIFO Writer acknowledges a committed prefix. Its transaction
        evidence must also contain this exact event ID. This does not use the
        Research-only durable_at map or change any policy/deadline. Final drain,
        checkpoint and receipt restoration remain separate success gates.
        """
        if self.batch_sink is None:
            raise ValueError("AUDIT_STRICT_COMMIT_SCOPE_INVALID")
        event = json.loads(json.dumps(event, allow_nan=False))
        event.setdefault("audit_event_id", self.instance_id + ":barrier:" + uuid4().hex)
        identifier = event["audit_event_id"]
        deadline = min(deadline, self.clock() + self.policy.audit_writer_stall_seconds)
        if deadline <= self.clock():
            raise TimeoutError("AUDIT_COMMIT_BARRIER_DEADLINE")
        if not self.submit(event):
            raise RuntimeError("AUDIT_COMMIT_BARRIER_REJECTED")
        with self.lock:
            # A racing observer may add events. Waiting for the larger prefix
            # is conservative; it can never acknowledge our event prematurely.
            prefix = self.enqueued
        while True:
            failure = self.health()
            with self.progress:
                if failure or self.error:
                    raise RuntimeError("AUDIT_COMMIT_BARRIER_FAILED:" + (failure or self.error))
                remaining = deadline - self.clock()
                if remaining <= 0:
                    self.error = self.error or "AUDIT_COMMIT_BARRIER_DEADLINE"
                    raise TimeoutError(self.error)
                if self.written >= prefix:
                    transaction = next(
                        (
                            item
                            for item in reversed(self.timings)
                            if identifier
                            in (item.get("storage_timing") or {}).get("committed_event_ids", [])
                        ),
                        None,
                    )
                    storage = (transaction or {}).get("storage_timing") or {}
                    if (
                        not transaction
                        or not transaction["success"]
                        or storage.get("transaction_complete") is not True
                        or storage.get("deadline_exceeded")
                        or storage.get("post_commit_failure")
                        or transaction["end"] >= deadline
                        or (
                            self.durability_policy is None
                            and self.acknowledged_within_budget < prefix
                        )
                    ):
                        self.error = self.error or "AUDIT_COMMIT_PROOF_MISSING"
                        raise RuntimeError(self.error)
                    return {
                        "audit_event_id": identifier,
                        "action": event.get("kind"),
                        "event_sha256": hashlib.sha256(
                            json.dumps(event, sort_keys=True, separators=(",", ":")).encode()
                        ).hexdigest(),
                        "committed_prefix": prefix,
                        "durable": True,
                        "deadline_met": True,
                        "committed_monotonic": transaction["end"],
                        "deadline_monotonic": deadline,
                    }
                if self.thread.ident is not None and not self.thread.is_alive():
                    self.error = self.error or "AUDIT_WRITER_EXITED"
                    raise RuntimeError(self.error)
                self.progress.wait(min(0.05, remaining))

    def critical(self, action: str, payload: dict) -> dict:
        """Durable, timed intent gate; never grants authority on a queued event."""
        if self.durability_policy is None or action not in {
            "SESSION_OPEN",
            "BUILD_IMAGE",
            "EXECUTE_AGENT",
            "AUTHORITY_CHANGE",
            "POLICY_CHANGE",
            "TERMINATE_AGENT",
        }:
            raise ValueError("AUDIT_CRITICAL_GATE_SCOPE_INVALID")
        deadline = self.clock() + self.durability_policy.critical_seconds
        identifier = self.instance_id + ":critical:" + uuid4().hex
        if not self.submit({"kind": action, "payload": payload, "audit_event_id": identifier}):
            raise RuntimeError("AUDIT_CRITICAL_REJECTED")
        with self.progress:
            while True:
                if self.error:
                    raise RuntimeError("AUDIT_CRITICAL_FAILED:" + self.error)
                committed = self.durable_at.get(identifier)
                if committed is not None and committed < deadline and self.clock() < deadline:
                    return {
                        "action": action,
                        "audit_event_id": identifier,
                        "durable": True,
                        "deadline_met": True,
                        "committed_monotonic": committed,
                        "deadline_monotonic": deadline,
                    }
                remaining = deadline - self.clock()
                if remaining <= 0 or (self.thread.ident is not None and not self.thread.is_alive()):
                    self.error = self.error or "AUDIT_CRITICAL_DEADLINE_OR_WRITER_EXIT"
                    self.stop.set()
                    raise RuntimeError(self.error)
                self.progress.wait(min(0.05, remaining))

    def _run(self):
        try:
            self._run_batches()
        finally:
            if self.finish_storage is not None:
                with self.lock:
                    self.finalizing = True
                    self.busy_since = self.clock()
                try:
                    result = self.finish_storage()
                    with self.lock:
                        self.storage_finalization = result
                        if result.get("verified") is not True:
                            self.error = self.error or "AUDIT_STORAGE_FINALIZATION_FAILED"
                except BaseException as error:
                    with self.lock:
                        owner = getattr(self.finish_storage, "__self__", None)
                        self.storage_finalization = {
                            "verified": False,
                            "error": type(error).__name__ + ":" + str(error),
                            "timing": getattr(owner, "finalization", None),
                        }
                        self.error = self.error or "AUDIT_STORAGE_FINALIZATION_FAILED"
                finally:
                    with self.lock:
                        self.finalizing, self.busy_since = False, None

    def _run_batches(self):
        while not self.stop.is_set() or not self.queue.empty():
            try:
                first = self.queue.get(timeout=0.02)
            except Empty:
                continue
            batch = [first]
            if self.batch_sink is not None and not (
                self.durability_policy is not None and first[1].get("audit_class") == "CRITICAL"
            ):
                batch_deadline = self.clock() + self.batch_window_seconds
                while len(batch) < 8:
                    try:
                        wait = max(0, batch_deadline - self.clock())
                        batch.append(
                            self.queue.get(timeout=wait)
                            if wait and not self.stop.is_set()
                            else self.queue.get_nowait()
                        )
                        if (
                            self.durability_policy is not None
                            and batch[-1][1].get("audit_class") == "CRITICAL"
                        ):
                            break
                    except Empty:
                        break
            start = self.clock()
            with self.lock:
                self.busy_since = start
                self.busy_class = (
                    "OPERATIONAL"
                    if all(event.get("audit_class") == "OPERATIONAL" for _, event in batch)
                    else "CRITICAL"
                )
            success = False
            durable_late = False
            operational_recovered = False
            storage_timing = None
            try:
                records = []
                for enqueued_at, event in batch:
                    if (
                        len(json.dumps(event, allow_nan=False).encode())
                        > self.policy.audit_record_maximum_bytes
                    ):
                        raise ValueError("AUDIT_RECORD_TOO_LARGE")
                    records.append(
                        {
                            **event,
                            "audit_transport": {
                                "enqueued_monotonic": enqueued_at,
                                "write_started_monotonic": start,
                                "queue_wait_seconds": start - enqueued_at,
                            },
                        }
                    )
                storage_timing = (
                    self.batch_sink(records)
                    if self.batch_sink is not None
                    else self.sink(records[0])
                )
                success = True
            except BaseException as error:
                storage_timing = getattr(error, "audit_timing", None)
                durable_late = bool(
                    isinstance(storage_timing, dict)
                    and storage_timing.get("transaction_complete") is True
                    and (
                        storage_timing.get("deadline_exceeded") is True
                        or storage_timing.get("post_commit_failure")
                    )
                    and storage_timing.get("committed") == len(batch)
                    and storage_timing.get("committed_event_ids")
                    == [event["audit_event_id"] for _, event in batch]
                )
                operational_recovered = bool(
                    self.durability_policy is not None
                    and durable_late
                    and not storage_timing.get("post_commit_failure")
                    and self.busy_class == "OPERATIONAL"
                    and self.clock() - start < self.durability_policy.operational_recovery_seconds
                )
                with self.lock:
                    if not operational_recovered:
                        self.error = self.error or "AUDIT_WRITER_FAILED:" + type(error).__name__
            finally:
                end = self.clock()
                with self.lock:
                    if isinstance(storage_timing, dict):
                        for stage, values in self.storage_latency.items():
                            seconds = storage_timing.get("stages", {}).get(stage, {}).get("seconds")
                            if seconds is not None and len(values) < 16384:
                                values.append(seconds)
                    self.timings.append(
                        dict(
                            kind=event.get("kind"),
                            enqueued=batch[0][0],
                            batch_size=len(batch),
                            start=start,
                            end=end,
                            duration_seconds=end - start,
                            success=success,
                            storage_timing=storage_timing,
                        )
                    )
                    self.timing_batches += 1
                    current_timing = self.timings[-1]
                    if (
                        self.slowest_timing is None
                        or current_timing["duration_seconds"]
                        > self.slowest_timing["duration_seconds"]
                    ):
                        self.slowest_timing = current_timing
                    # Keep receipts bounded; event transport timestamps remain in
                    # SQLite, and the worst complete transaction stays available.
                    if len(self.timings) > 32:
                        del self.timings[0]
                    if success or durable_late:
                        self.written += len(batch)
                        if self.durability_policy is not None:
                            for _, record in batch:
                                self.durable_at[record["audit_event_id"]] = end
                                self.undurable_events.pop(record["audit_event_id"], None)
                    if operational_recovered:
                        self.operational_delay_observed = True
                        self.recovered_operational_batches += 1
                        self.delayed_operational_ids.update(
                            record["audit_event_id"] for _, record in batch
                        )
                    if success:
                        self.acknowledged_within_budget += len(batch)
                    elif durable_late:
                        if storage_timing.get("deadline_exceeded") is True:
                            self.late_committed += len(batch)
                        else:
                            self.post_commit_failed += len(batch)
                    else:
                        self.failed_records.extend(event for _, event in batch)
                    self.last_progress, self.busy_since = end, None
                for _ in batch:
                    self.queue.task_done()
                with self.progress:
                    self.progress.notify_all()
            if not success and not operational_recovered:
                if not self.recover_accepted_on_failure:
                    return
                # No new submissions once error is latched. Drain only records
                # already accepted, within the caller's finish deadline. Never
                # replay a failed/uncertain transaction or clear its error.
                self.stop.set()

    def health(self) -> str | None:
        with self.lock:
            limit = self.policy.audit_writer_stall_seconds
            if (
                self.durability_policy is not None
                and self.busy_class == "OPERATIONAL"
                and not self.finalizing
            ):
                age = self.clock() - (
                    self.busy_since if self.busy_since is not None else self.last_progress
                )
                if age > self.durability_policy.operational_soft_seconds:
                    self.operational_delay_observed = True
                limit = self.durability_policy.operational_recovery_seconds
            elif self.durability_policy is not None and self.finalizing:
                limit = self.durability_policy.finalizer_seconds
            if (
                not self.error
                and (self.enqueued > self.written or self.finalizing)
                and self.clock()
                - (self.busy_since if self.busy_since is not None else self.last_progress)
                > limit
            ):
                self.error = "AUDIT_WRITER_STALLED"
            if (
                not self.error
                and self.thread.ident is not None
                and not self.thread.is_alive()
                and not self.stop.is_set()
            ):
                self.error = "AUDIT_WRITER_EXITED"
            return self.error

    def finish(self, deadline: float) -> dict:
        self.stop.set()
        self.thread.join(timeout=max(0, deadline - self.clock()))
        with self.lock:
            if self.thread.is_alive():
                self.error = self.error or "AUDIT_DRAIN_TIMEOUT"
            return dict(
                error=self.error,
                thread_stopped=not self.thread.is_alive(),
                enqueued=self.enqueued,
                committed=self.written,
                acknowledged_within_budget=self.acknowledged_within_budget,
                committed_over_deadline=self.late_committed,
                committed_post_failure=self.post_commit_failed,
                operational_delay_observed=self.operational_delay_observed,
                recovered_operational_batches=self.recovered_operational_batches,
                delayed_operational_event_ids=sorted(self.delayed_operational_ids),
                delivery_complete=not self.thread.is_alive()
                and self.enqueued == self.written
                and not self.rejected,
                failed_records=list(self.failed_records),
                uncommitted_events=list(self.undurable_events.values()),
                storage_finalization=self.storage_finalization,
                storage_latency_seconds={
                    name: self._latency_summary(values)
                    for name, values in self.storage_latency.items()
                },
                rejected=self.rejected,
                pending=self.queue.qsize(),
                timings=list(self.timings),
                timing_batches=self.timing_batches,
                slowest_timing=self.slowest_timing,
                drained=not self.error
                and not self.thread.is_alive()
                and self.enqueued == self.written
                and not self.rejected,
            )

    @staticmethod
    def _latency_summary(values: list[float]) -> dict:
        ordered = sorted(values)
        count = len(ordered)
        return {
            "count": count,
            "P50": ordered[(count + 1) // 2 - 1] if count else None,
            "P95": ordered[(count * 95 + 99) // 100 - 1] if count else None,
            "max": ordered[-1] if count else None,
            "scope": "All measured transactions including failed/late commits; nearest-rank quantiles",
        }


class BuildObservation:
    """Sampler does no SQLite or Docker I/O. Controller detects a stalled sampler."""

    def __init__(
        self,
        sample: Callable[[], BuildHostSample],
        policy: BuildKitWatchdogPolicy,
        emit: Callable[[dict], None],
        *,
        clock=time.monotonic,
        batch_sink: Callable[[list[dict]], dict] | None = None,
        recover_accepted_on_failure: bool = False,
        batch_window_seconds: float = 0,
        finish_storage: Callable[[], dict] | None = None,
        durability_policy: DevTestAuditDurabilityPolicy | None = None,
        load_memory_policy: dict | None = None,
        load_diagnostics: Callable[[], dict] | None = None,
        camera_memory_policy: dict | None = None,
        camera_diagnostics: Callable[[], dict] | None = None,
    ):
        self.sample, self.policy, self.clock = sample, policy, clock
        self.audit = QueuedBuildAudit(
            emit,
            policy,
            clock=clock,
            batch_sink=batch_sink,
            recover_accepted_on_failure=recover_accepted_on_failure,
            batch_window_seconds=batch_window_seconds,
            finish_storage=finish_storage,
            durability_policy=durability_policy,
        )
        self.pressure = BuildPressureGuard(
            policy, load_memory_policy, camera_policy=camera_memory_policy
        )
        self.camera_diagnostics = camera_diagnostics
        self.load_diagnostics = load_diagnostics
        self.previous_load_diagnostics = None
        self.observation_errors = []
        self.awaiting_recovery = False
        self.stop = Event()
        self.ready = Event()
        self.lock = Lock()
        self.first_failure = None
        self.failure_stage = None
        self.failure_details = {}
        self.baseline = self.latest = None
        self.sample_count = 0
        self.max_gap = 0
        self.last_completed = None
        self.started = None
        self.timings = []
        self.wait_timings = []
        self.thread = Thread(target=self._run, name="build-host-observer", daemon=True)

    def fail(self, reason: str, stage: str, details: dict | None = None) -> None:
        with self.lock:
            if self.first_failure is None:
                self.first_failure, self.failure_stage = reason, stage
                self.failure_details = details or {}

    def _sampler_details(self) -> dict:
        owner = getattr(self.sample, "__self__", None)
        timings = dict(getattr(owner, "last_timings", {}))
        return dict(
            detected_monotonic=self.clock(),
            pending_io_stage=getattr(owner, "active_stage", None),
            pending_io_started=getattr(owner, "active_started", None),
            completed_io_seconds=timings,
            last_completed_io_stage=next(reversed(timings), None),
        )

    def start(self) -> None:
        self.started = self.clock()
        self.audit.start()
        self.thread.start()

    def _run(self):
        due = self.started
        while not self.stop.is_set():
            wait_start = self.clock()
            stopped = self.stop.wait(max(0, due - wait_start))
            wait_end = self.clock()
            self.wait_timings.append(
                dict(
                    start=wait_start,
                    end=wait_end,
                    due=due,
                    excess_seconds=max(0, wait_end - max(due, wait_start)),
                )
            )
            if stopped:
                break
            begin = self.clock()
            if begin - self.started > self.policy.total_seconds:
                self.fail("TOTAL_DEADLINE", "OBSERVER_LIFETIME")
                self.ready.set()
                return
            scheduling_lag = max(0, begin - due)
            try:
                current = self.sample()
                load_diagnostics = None
                camera_diagnostics = None
                if self.pressure.camera_policy is not None and self.camera_diagnostics:
                    camera_diagnostics = self.camera_diagnostics()
                load_reason = None
                if self.pressure.load_active and self.load_diagnostics:
                    from adaptive_agent_harness.runtime.oci_io import load_daemon_continuity

                    load_diagnostics = self.load_diagnostics()
                    if self.previous_load_diagnostics is not None:
                        load_reason = load_daemon_continuity(
                            self.previous_load_diagnostics, load_diagnostics
                        )
                    self.previous_load_diagnostics = load_diagnostics
                else:
                    self.previous_load_diagnostics = None
                end = self.clock()
                baseline = self.baseline or current
                reason = load_reason or self.pressure.evaluate(current, baseline, end)
                self.awaiting_recovery = False
                with self.lock:
                    gap = 0 if self.last_completed is None else end - self.last_completed
                    self.max_gap = max(self.max_gap, gap)
                    self.baseline, self.latest, self.last_completed = baseline, current, end
                    self.sample_count += 1
                    self.timings.append(
                        dict(
                            expected_start=due,
                            actual_start=begin,
                            end=end,
                            scheduling_lag_seconds=scheduling_lag,
                            sample_seconds=end - begin,
                            gap_seconds=gap,
                        )
                    )
                if (
                    gap > self.policy.maximum_sample_gap_seconds
                    or scheduling_lag > self.policy.maximum_sample_gap_seconds
                ):
                    reason = reason or "HOST_OBSERVATION_GAP"
                if reason:
                    # Latch safety failure before enqueue; persistence cannot delay cancellation.
                    self.fail(
                        reason,
                        "SAMPLER_OR_SCHEDULING",
                        {
                            "sample": current.model_dump(mode="json"),
                            "observation_timing": dict(self.timings[-1]),
                        },
                    )
                if not self.audit.submit(
                    dict(
                        kind="HOST_SAMPLE",
                        sample=current.model_dump(mode="json"),
                        observation_timing=self.timings[-1],
                        **(
                            {
                                (
                                    "camera_memory_warning"
                                    if self.pressure.camera_policy is not None
                                    else "load_memory_warning"
                                ): self.pressure.load_warning
                            }
                            if self.pressure.load_warning
                            else {}
                        ),
                        **(
                            {"camera_memory_diagnostics": camera_diagnostics}
                            if camera_diagnostics is not None
                            else {}
                        ),
                        **(
                            {"load_diagnostics": load_diagnostics}
                            if load_diagnostics is not None
                            else {}
                        ),
                    )
                ):
                    self.fail(self.audit.health() or "AUDIT_SUBMISSION_FAILED", "AUDIT_QUEUE")
                self.ready.set()
                if reason:
                    return
                due = max(due + self.policy.interval_seconds, end)
            except BaseException as error:
                recoverable = (
                    isinstance(self.policy, DevTestBuildKitWatchdogPolicy)
                    and isinstance(error, OSError)
                    and error.errno in {errno.EAGAIN, errno.EINTR, errno.EIO, errno.ETIMEDOUT}
                    and len(self.observation_errors) < self.policy.observation_failures_allowed
                )
                if recoverable:
                    event = dict(
                        kind="TRANSIENT_OBSERVATION_ERROR",
                        error=type(error).__name__,
                        errno=error.errno,
                        at=self.clock(),
                        details=self._sampler_details(),
                    )
                    self.observation_errors.append(event)
                    self.awaiting_recovery = True
                    if not self.audit.submit(event):
                        self.fail(self.audit.health() or "AUDIT_SUBMISSION_FAILED", "AUDIT_QUEUE")
                        self.ready.set()
                        return
                    # Keep the last valid heartbeat and low-memory start. An error is not a sample.
                    due = max(due + self.policy.interval_seconds, self.clock())
                    continue
                self.fail(
                    "OBSERVATION_FAILED:" + type(error).__name__,
                    "SAMPLER_READ",
                    self._sampler_details(),
                )
                self.ready.set()
                return

    def poll(self) -> str | None:
        error = self.audit.health()
        if error:
            self.fail(error, "AUDIT_WRITER")
        with self.lock:
            last = self.last_completed if self.last_completed is not None else self.started
        if last is not None and self.clock() - last > self.policy.maximum_sample_gap_seconds:
            self.fail("HOST_OBSERVATION_GAP", "CONTROLLER_STALE_HEARTBEAT", self._sampler_details())
        if self.started is not None and not self.thread.is_alive() and not self.stop.is_set():
            self.fail("OBSERVATION_THREAD_EXITED", "SAMPLER_THREAD")
        return self.first_failure

    def check(self) -> None:
        reason = self.poll()
        if reason:
            raise RuntimeError(reason)

    def finish(self, deadline: float) -> dict:
        self.stop.set()
        self.thread.join(timeout=max(0, deadline - self.clock()))
        if self.thread.is_alive():
            self.fail("OBSERVER_STOP_TIMEOUT", "CLEANUP")
        if self.awaiting_recovery or not self.sample_count:
            self.fail("OBSERVATION_RECOVERY_UNCONFIRMED", "CLEANUP")
        writer = self.audit.finish(deadline)
        if not writer["drained"]:
            self.fail(writer["error"] or "AUDIT_INCOMPLETE", "AUDIT_DRAIN")
        return dict(
            first_failure=self.first_failure,
            failure_stage=self.failure_stage,
            failure_details=dict(self.failure_details),
            sample_count=self.sample_count,
            baseline_sample=self.baseline.model_dump(mode="json") if self.baseline else None,
            last_sample=self.latest.model_dump(mode="json") if self.latest else None,
            observation_errors=list(self.observation_errors),
            observation_recovery_confirmed=bool(self.sample_count and not self.awaiting_recovery),
            maximum_gap_seconds=self.max_gap,
            observer_stopped=not self.thread.is_alive(),
            observer_timings=list(self.timings),
            observer_wait_timings=list(self.wait_timings),
            audit=writer,
            verified=not self.first_failure and writer["drained"] and not self.thread.is_alive(),
        )
