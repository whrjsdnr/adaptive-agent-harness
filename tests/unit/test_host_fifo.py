"""Bounded FIFO and shared reservations with inert, already-authorized mock handles."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts import Fact, ResourceLimits, known
from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash
from adaptive_agent_harness.contracts.scheduling import (
    HarnessQueueRequest,
    HarnessQueueSnapshot,
    HarnessQueueTransition,
    HostReservationSnapshot,
    HostResourceAvailability,
)
from adaptive_agent_harness.orchestration.environments import HostHarnessManager


def alter(model, **changes):
    return type(model).model_validate({**model.model_dump(), **changes})


def availability(cpu=2.0, ram=1024):
    return HostResourceAvailability(
        cpu_cores=Fact()
        if cpu is None
        else known(cpu, "mock allocatable pool", EvidenceKind.SIMULATED),
        ram_bytes=Fact()
        if ram is None
        else known(ram, "mock allocatable pool", EvidenceKind.SIMULATED),
    )


def manager(**kwargs):
    return HostHarnessManager(
        ResourceLimits(cpu_cores=2.0, ram_bytes=1024), availability=availability(), **kwargs
    )


def request(cpu=1.0, ram=512, **kwargs):
    return HarnessQueueRequest(
        harness_id=uuid4(),
        run_id=uuid4(),
        limits=ResourceLimits(cpu_cores=cpu, ram_bytes=ram),
        **kwargs,
    )


class Handle:
    def __init__(self, name="fixture", log=None, *, start_failure=False, stop_result=True):
        self.name, self.log = name, log if log is not None else []
        self.start_failure, self.stop_result = start_failure, stop_result
        self.starts = self.stops = 0

    def start(self):
        self.starts += 1
        self.log.append(self.name + ".start")
        if self.start_failure:
            raise RuntimeError("private fixture failure must not be logged")

    def stop(self):
        self.stops += 1
        self.log.append(self.name + ".stop")
        if isinstance(self.stop_result, Exception):
            raise self.stop_result
        return self.stop_result


def test_a_b_c_fifo_finish_and_cancellation():
    m, log = manager(), []
    requests = [request() for _ in range(3)]
    handles = [Handle(name, log) for name in "ABC"]
    for req, handle in zip(requests, handles, strict=True):
        assert m.submit(req, handle).state == "QUEUED"
    assert m.dispatch_next().request == requests[0]
    assert m.dispatch_next() is None
    assert [s.request for s in m.queue()] == requests[1:]
    m.finish(requests[0].run_id, exit_code=0)
    assert m.status(requests[0].request_id).state == "COMPLETED"
    assert m.dispatch_next().request == requests[1]
    assert m.cancel(requests[1].request_id).state == "CANCELLED"
    assert m.dispatch_next().request == requests[2]
    m.finish(requests[2].run_id, exit_code=0)
    assert log == ["A.start", "B.start", "B.stop", "C.start"]
    assert not m.resource_snapshot().reservations
    assert [t.state for t in m.status(requests[0].request_id).transitions] == [
        "QUEUED",
        "RESERVED",
        "STARTING",
        "RUNNING",
        "COMPLETED",
    ]


def test_strict_fifo_does_not_backfill_smaller_request():
    m = manager(max_concurrent=2)
    running = uuid4()
    m.start(running, ResourceLimits(cpu_cores=1.0, ram_bytes=512), Handle())
    large, small = request(cpu=2.0), request()
    m.submit(large, Handle())
    m.submit(small, Handle())
    assert m.dispatch_next() is None
    assert m.status(large.request_id).error_code == "RESOURCE_WAIT"
    assert m.status(small.request_id).state == "QUEUED"
    m.finish(running, exit_code=0)
    assert m.dispatch_next().request == large
    assert m.dispatch_next() is None


@pytest.mark.parametrize("cpu,ram", [(3.0, 512), (1.0, 1025)])
def test_impossible_request_rejected_before_registration(cpu, ram):
    m, handle = manager(), Handle()
    with pytest.raises(ValueError, match="RESOURCE_UNSATISFIABLE"):
        m.submit(request(cpu, ram), handle)
    assert not m.queue() and not m.resource_snapshot().reservations and handle.starts == 0


@pytest.mark.parametrize("cpu,ram", [(None, None), (2.0, None), (None, 1024), (0.0, 0)])
def test_unknown_and_zero_availability_never_assume_capacity(cpu, ram):
    m = HostHarnessManager(ResourceLimits(cpu_cores=2.0, ram_bytes=1024))
    req = request()
    m.submit(req, Handle())
    m.update_availability(availability(cpu, ram))
    assert m.dispatch_next() is None and m.status(req.request_id).state == "QUEUED"
    snapshot = m.resource_snapshot()
    if cpu is None:
        assert snapshot.remaining_cpu_cores is None
    if ram is None:
        assert snapshot.remaining_ram_bytes is None
    m.update_availability(availability())
    assert m.dispatch_next().state == "RUNNING"


def test_profile_totals_are_not_allocatable_resources(host):
    m = HostHarnessManager(
        ResourceLimits(cpu_cores=4.0, ram_bytes=2 * 1024**3),
        host_profile=host,
        availability=availability(cpu=2.0, ram=1024**3),
    )
    req = request(cpu=3.0, ram=1024**3)
    m.submit(req, Handle())
    assert m.dispatch_next() is None
    assert m.resource_snapshot().host_profile_sha256 == content_hash(host.model_dump(mode="json"))
    assert m.resource_snapshot().reserved_cpu_cores == 0
    assert host.hardware.resources.cpu_cores.value == 8


def test_unknown_profile_and_inconsistent_host_input_block(host):
    resources = alter(host.hardware.resources, cpu_cores=Fact())
    unknown = alter(host, hardware=alter(host.hardware, resources=resources))
    m = HostHarnessManager(
        ResourceLimits(cpu_cores=2.0, ram_bytes=1024),
        host_profile=unknown,
        availability=availability(),
    )
    req = request()
    m.submit(req, Handle())
    assert m.reserve_next() is None
    assert m.status(req.request_id).error_code == "HOST_PROFILE_RESOURCE_UNKNOWN"
    with pytest.raises(ValueError, match="HOST_BUDGET_EXCEEDS_PROFILE"):
        HostHarnessManager(ResourceLimits(cpu_cores=100.0, ram_bytes=1024), host_profile=host)
    with pytest.raises(ValueError, match="AVAILABILITY_EXCEEDS_HOST_PROFILE"):
        HostHarnessManager(
            ResourceLimits(cpu_cores=2.0, ram_bytes=1024),
            host_profile=host,
            availability=availability(100.0),
        )


def test_reserved_cancel_releases_once_without_runtime_call():
    m, req, handle = manager(), request(), Handle()
    m.submit(req, handle)
    assert m.reserve_next().state == "RESERVED"
    assert m.resource_snapshot().reserved_cpu_cores == 1
    assert handle.starts == handle.stops == 0
    cancelled = m.cancel(req.request_id)
    assert cancelled.state == "CANCELLED" and cancelled.termination == "NOT_STARTED"
    assert m.cancel(req.request_id) == cancelled
    assert not m.resource_snapshot().reservations
    assert handle.starts == handle.stops == 0
    with pytest.raises(ValueError, match="NOT_RESERVED"):
        m.start_reserved(req.request_id)


def test_queued_cancel_and_terminal_cancel_are_idempotent():
    m, req, other = manager(), request(), request()
    first, second = Handle(), Handle()
    m.submit(req, first)
    m.submit(other, second)
    assert m.cancel(req.request_id).state == "CANCELLED"
    assert m.dispatch_next().request == other
    m.finish(other.run_id, exit_code=0)
    before = m.status(other.request_id)
    assert m.cancel(other.request_id) == before and second.stops == 0
    assert not m.resource_snapshot().reservations


@pytest.mark.parametrize("stopped", [False, None, "yes", RuntimeError("private")])
def test_unconfirmed_stop_keeps_reservation_and_prevents_duplicate_cancel(stopped):
    m, req, other = manager(), request(), request()
    handle = Handle(stop_result=stopped)
    m.submit(req, handle)
    m.submit(other, Handle())
    m.dispatch_next()
    state = m.cancel(req.request_id)
    assert (
        state.state == "RUNNING" and state.cancel_requested and state.termination == "UNCONFIRMED"
    )
    assert state.error_code == "STOP_UNCONFIRMED" and state.reservation_held
    assert m.list()[0].state == "UNKNOWN"
    assert m.dispatch_next() is None
    assert m.cancel(req.request_id) == state and handle.stops == 1
    handle.stop_result = True
    m.stop(req.run_id)  # Explicit authorized runtime stop, not an automatic retry.
    assert m.status(req.request_id).state == "CANCELLED"
    assert m.dispatch_next().request == other


def test_start_failure_cleans_only_after_confirmed_stop():
    m, req, other = manager(), request(), request()
    handle = Handle(start_failure=True)
    m.submit(req, handle)
    m.submit(other, Handle())
    failed = m.dispatch_next()
    assert failed.state == "FAILED" and failed.error_code == "START_FAILED"
    assert failed.termination == "CONFIRMED" and not failed.reservation_held
    assert handle.starts == handle.stops == 1
    assert "private fixture" not in failed.model_dump_json()
    assert m.dispatch_next().request == other


@pytest.mark.parametrize("recovery", ["stop", "finish"])
def test_partial_start_unknown_retains_resources_until_explicit_confirmation(recovery):
    m, req = manager(), request()
    handle = Handle(start_failure=True, stop_result=False)
    m.submit(req, handle)
    state = m.dispatch_next()
    assert (
        state.state == "STARTING" and state.error_code == "START_FAILED" and state.reservation_held
    )
    assert m.list()[0].state == "UNKNOWN" and m.resource_snapshot().reserved_cpu_cores == 1
    assert m.dispatch_next() is None
    if recovery == "stop":
        handle.stop_result = True
        m.stop(req.run_id)
    else:
        m.finish(req.run_id, exit_code=0)
    state = m.status(req.request_id)
    assert state.state == "FAILED" and state.error_code == "START_FAILED"
    assert not m.resource_snapshot().reservations
    assert handle.starts == 1


def test_reservation_admission_is_revalidated_before_start():
    m, req, handle = manager(), request(), Handle()
    m.submit(req, handle)
    m.reserve_next()
    m.update_availability(availability(None, None))
    with pytest.raises(ValueError, match="RESOURCE_AVAILABILITY_UNKNOWN"):
        m.start_reserved(req.request_id)
    assert m.status(req.request_id).state == "RESERVED" and handle.starts == 0
    assert m.resource_snapshot().reserved_cpu_cores == 1
    m.cancel(req.request_id)
    assert not m.resource_snapshot().reservations


def test_availability_shrink_never_evicts_or_forgets_active_reservations():
    m, a, b = manager(), request(), request()
    m.submit(a, Handle())
    m.submit(b, Handle())
    m.dispatch_next()
    m.update_availability(availability(0.0, 0))
    assert m.dispatch_next() is None
    assert m.status(a.request_id).state == "RUNNING"
    assert (
        m.resource_snapshot().reserved_cpu_cores == 1
        and m.resource_snapshot().remaining_cpu_cores == 0
    )
    m.finish(a.run_id, exit_code=1)
    assert m.dispatch_next() is None
    m.update_availability(availability())
    assert m.dispatch_next().request == b


def test_duplicate_request_run_and_queue_history_limits():
    m = manager(max_queue_size=1, max_retained_requests=2)
    req, other = request(), request()
    m.submit(req, Handle())
    with pytest.raises(ValueError, match="DUPLICATE"):
        m.submit(req, Handle())
    with pytest.raises(ValueError, match="DUPLICATE"):
        m.submit(alter(other, run_id=req.run_id), Handle())
    with pytest.raises(ValueError, match="QUEUE_FULL"):
        m.submit(other, Handle())
    m.cancel(req.request_id)
    m.submit(other, Handle())
    m.cancel(other.request_id)
    with pytest.raises(ValueError, match="HISTORY_LIMIT"):
        m.submit(request(), Handle())
    with pytest.raises(ValueError, match="DUPLICATE"):
        m.submit(req, Handle())


def test_direct_legacy_runs_and_queued_runs_share_budget_without_bypass():
    m = manager(max_concurrent=2)
    legacy = uuid4()
    m.start(legacy, ResourceLimits(cpu_cores=1.0, ram_bytes=512), Handle())
    req = request(cpu=2.0)
    m.submit(req, Handle())
    assert m.dispatch_next() is None
    with pytest.raises(ValueError, match="FIFO_REQUESTS_PENDING"):
        m.start(uuid4(), ResourceLimits(cpu_cores=0.1, ram_bytes=1), Handle())
    m.finish(legacy, exit_code=0)
    m.reserve_next()
    with pytest.raises(ValueError, match="FIFO_REQUESTS_PENDING"):
        m.start(req.run_id, req.limits, Handle())
    assert m.start_reserved(req.request_id).state == "RUNNING"


def test_decimal_cpu_reservations_do_not_exceed_capacity():
    m = HostHarnessManager(
        ResourceLimits(cpu_cores=0.3, ram_bytes=1024),
        max_concurrent=2,
        availability=availability(0.3),
    )
    a, b = request(cpu=0.1), request(cpu=0.2)
    m.submit(a, Handle())
    m.submit(b, Handle())
    assert m.dispatch_next().state == "RUNNING"
    assert m.dispatch_next().state == "RUNNING"
    assert m.resource_snapshot().reserved_cpu_cores == 0.3
    assert m.resource_snapshot().remaining_cpu_cores == 0


def test_concurrent_dispatch_never_overtakes_or_over_reserves():
    m, log = manager(max_concurrent=2), []
    reqs = [request() for _ in range(6)]
    handles = [Handle(str(i), log) for i in range(6)]
    for req, handle in zip(reqs, handles, strict=True):
        m.submit(req, handle)
    with ThreadPoolExecutor(max_workers=6) as executor:
        list(executor.map(lambda _: m.dispatch_next(), range(6)))
    m.dispatch_next()  # A dispatch that saw a reserved predecessor may have returned None.
    assert log == ["0.start", "1.start"]
    assert m.resource_snapshot().reserved_cpu_cores == 2
    assert sum(h.starts for h in handles) == 2
    assert [s.request for s in m.queue()] == reqs[2:]


def test_starting_is_visible_and_cancellation_is_deferred_without_locking_queries():
    entered, release = Event(), Event()

    class SlowStart(Handle):
        def start(self):
            super().start()
            entered.set()
            assert release.wait(3)

    m, req, handle = manager(), request(), SlowStart()
    m.submit(req, handle)
    thread = Thread(target=m.dispatch_next)
    thread.start()
    try:
        assert entered.wait(3)
        assert m.status(req.request_id).state == "STARTING"
        assert m.cancel(req.request_id).cancel_requested
        m.cancel(req.request_id)
        assert handle.stops == 0 and m.resource_snapshot().reserved_cpu_cores == 1
    finally:
        release.set()
        thread.join(3)
    assert not thread.is_alive()
    assert m.status(req.request_id).state == "CANCELLED" and handle.stops == 1
    assert not m.resource_snapshot().reservations


def test_stop_finish_race_does_not_release_another_jobs_reservation():
    entered, release = Event(), Event()

    class SlowStop(Handle):
        def stop(self):
            super().stop()
            entered.set()
            assert release.wait(3)
            return True

    m, a, b, handle = manager(), request(), request(), SlowStop()
    m.submit(a, handle)
    m.submit(b, Handle())
    m.dispatch_next()
    thread = Thread(target=lambda: m.cancel(a.request_id))
    thread.start()
    try:
        assert entered.wait(3)
        assert m.cancel(a.request_id).cancel_requested
        m.stop(a.run_id)  # In-flight duplicate stop does not call the handle twice.
        assert handle.stops == 1
        m.finish(a.run_id, exit_code=1)
        assert m.dispatch_next().request == b
    finally:
        release.set()
        thread.join(3)
    assert not thread.is_alive()
    assert m.status(a.request_id).state == "CANCELLED"
    assert set(m.resource_snapshot().reservations) == {b.run_id}
    assert handle.stops == 1


@pytest.mark.parametrize(
    "previous,next_state",
    [
        ("QUEUED", "COMPLETED"),
        ("RESERVED", "RUNNING"),
        ("COMPLETED", "RUNNING"),
        ("RUNNING", "QUEUED"),
    ],
)
def test_invalid_state_transitions_rejected(previous, next_state):
    with pytest.raises(ValidationError, match="INVALID_HARNESS_QUEUE_TRANSITION"):
        HarnessQueueTransition(previous=previous, state=next_state)


def test_duplicate_finish_and_invalid_exit_code_never_release_twice():
    m, req = manager(), request()
    m.submit(req, Handle())
    m.dispatch_next()
    for invalid in (None, True, "0"):
        with pytest.raises(ValueError, match="CONFIRMED_EXIT_CODE_REQUIRED"):
            m.finish(req.run_id, exit_code=invalid)
        assert m.resource_snapshot().reserved_cpu_cores == 1
    m.finish(req.run_id, exit_code=0)
    with pytest.raises(ValueError, match="HARNESS_NOT_RUNNING"):
        m.finish(req.run_id, exit_code=0)
    assert not m.resource_snapshot().reservations


def test_contracts_json_and_snapshot_consistency():
    m, req = manager(), request()
    m.submit(req, Handle())
    state = m.dispatch_next()
    assert HarnessQueueRequest.model_validate_json(req.model_dump_json()) == req
    assert HarnessQueueSnapshot.model_validate_json(state.model_dump_json()) == state
    snapshot = m.resource_snapshot()
    assert HostReservationSnapshot.model_validate_json(snapshot.model_dump_json()) == snapshot
    with pytest.raises(ValidationError, match="RESERVATION_STATE_MISMATCH"):
        alter(state, reservation_held=False)
    with pytest.raises(ValidationError):
        HarnessQueueRequest.model_validate({**req.model_dump(), "argv": ["never-execute"]})
    with pytest.raises(ValidationError, match="EXPLICIT_RUN_BUDGET_REQUIRED"):
        alter(req, limits=ResourceLimits(cpu_cores=1.0))


def test_legacy_api_results_and_default_unknown_queue_availability():
    m, run = HostHarnessManager(ResourceLimits(cpu_cores=1.0, ram_bytes=512)), uuid4()
    assert m.start(run, ResourceLimits(cpu_cores=1.0, ram_bytes=512), Handle()).state == "RUNNING"
    assert m.stop(run).state == "STOPPED"
    req = request()
    m.submit(req, Handle())
    assert m.dispatch_next() is None
    assert m.status(req.request_id).error_code == "RESOURCE_AVAILABILITY_UNKNOWN"
    m.cancel(req.request_id)
    with pytest.raises(ValueError, match="HOST_RESOURCE_BUDGET_EXCEEDED"):
        m.start(uuid4(), req.limits, Handle())


def test_early_exit_notification_is_deferred_until_start_returns():
    m, req = manager(), request()

    class ImmediateExit(Handle):
        def start(self):
            super().start()
            assert m.finish(req.run_id, exit_code=0).state == "STARTING"
            assert m.resource_snapshot().reserved_cpu_cores == 1
            assert m.status(req.request_id).termination == "UNCONFIRMED"
            with pytest.raises(ValueError, match="CONFLICTING_START_EXIT_NOTIFICATION"):
                m.finish(req.run_id, exit_code=1)

    m.submit(req, ImmediateExit())
    state = m.dispatch_next()
    assert state.state == "COMPLETED" and state.exit_code == 0
    assert not m.resource_snapshot().reservations


def test_legacy_start_preserves_immediate_finish_callback():
    m, run = manager(), uuid4()

    class ImmediateExit(Handle):
        def start(self):
            m.finish(run, exit_code=0)

    assert (
        m.start(run, ResourceLimits(cpu_cores=1.0, ram_bytes=512), ImmediateExit()).state
        == "FINISHED"
    )
    assert not m.resource_snapshot().reservations


def test_interrupt_during_start_records_failure_and_cleans_reservation():
    class Interrupted(BaseException):
        pass

    class InterruptStart(Handle):
        def start(self):
            super().start()
            raise Interrupted()

    m, req, handle = manager(), request(), InterruptStart()
    m.submit(req, handle)
    with pytest.raises(Interrupted):
        m.dispatch_next()
    assert m.status(req.request_id).state == "FAILED"
    assert handle.stops == 1 and not m.resource_snapshot().reservations


def test_interrupt_during_stop_preserves_unknown_and_allows_explicit_recovery():
    class Interrupted(BaseException):
        pass

    class InterruptStop(Handle):
        interrupt = True

        def stop(self):
            if self.interrupt:
                self.stops += 1
                raise Interrupted()
            return super().stop()

    m, req, handle = manager(), request(), InterruptStop()
    m.submit(req, handle)
    m.dispatch_next()
    with pytest.raises(Interrupted):
        m.cancel(req.request_id)
    assert m.status(req.request_id).termination == "UNCONFIRMED"
    assert m.resource_snapshot().reserved_cpu_cores == 1
    handle.interrupt = False
    m.stop(req.run_id)
    assert m.status(req.request_id).state == "CANCELLED"
    assert not m.resource_snapshot().reservations


def test_failed_exit_and_snapshot_ownership_are_explicit():
    m, req = manager(), request()
    m.submit(req, Handle())
    m.dispatch_next()
    copy = m.resource_snapshot()
    copy.reservations.clear()
    assert m.resource_snapshot().reserved_cpu_cores == 1
    m.finish(req.run_id, exit_code=2)
    state = m.status(req.request_id)
    assert state.state == "FAILED" and state.exit_code == 2 and not state.reservation_held


def test_corrupted_reservation_totals_cannot_be_restored_as_valid_snapshot():
    m, req = manager(), request()
    m.submit(req, Handle())
    m.reserve_next()
    with pytest.raises(ValidationError, match="RESERVATION_TOTAL_MISMATCH"):
        alter(m.resource_snapshot(), reserved_ram_bytes=0)
    with pytest.raises(ValueError, match="EXPLICIT_HOST_BUDGET_REQUIRED"):
        HostHarnessManager(ResourceLimits(cpu_cores=1.0))
    with pytest.raises(ValueError, match="INVALID_HOST_QUEUE_LIMIT"):
        manager(max_queue_size=2, max_retained_requests=1)


def test_explicit_priority_is_fifo_within_priority_and_never_preempts():
    m = manager(allow_priority=True)
    low, high1, high2 = request(priority=1), request(priority=5), request(priority=5)
    for row in (low, high1, high2):
        m.submit(row, Handle())
    assert [s.request.request_id for s in m.queue()] == [
        high1.request_id,
        high2.request_id,
        low.request_id,
    ]
    first = m.reserve_next()
    urgent = request(priority=9)
    m.submit(urgent, Handle())
    assert first.request.request_id == high1.request_id
    assert m.reserve_next() is None  # No replacement of an existing reservation.
    m.cancel(first.request.request_id)
    assert m.reserve_next().request.request_id == urgent.request_id


def test_priority_checkpoint_order_is_validated_and_survives_recovery():
    from datetime import UTC, datetime

    from adaptive_agent_harness.contracts.persistence import HostCheckpoint
    from adaptive_agent_harness.orchestration.state_codec import capture_host, restore_host

    m = manager(allow_priority=True)
    rows = [request(priority=p) for p in (0, 3, 3, 1)]
    for row in rows:
        m.submit(row, Handle())
    checkpoint = capture_host(m, datetime.now(UTC))
    serialized = checkpoint.model_dump()
    restored = manager()
    restore_host(restored, HostCheckpoint.model_validate(serialized), recovered=True)
    assert [r.request.run_id for r in restored.queue()] == [r.request.run_id for r in m.queue()]
    assert restored.resource_snapshot().reserved_ram_bytes == 0
    with pytest.raises(ValueError, match="FIFO_ORDER_INVALID"):
        HostCheckpoint.model_validate({**serialized, "fifo": tuple(reversed(checkpoint.fifo))})
    assert "priority" not in request().model_dump(mode="json")  # Legacy fingerprints preserved.


def test_default_manager_keeps_managed_fifo_policy():
    m = manager()
    with pytest.raises(ValueError, match="PRIORITY_POLICY_NOT_ENABLED"):
        m.submit(request(priority=1), Handle())
    assert m.queue() == () and m.resource_snapshot().reserved_ram_bytes == 0
