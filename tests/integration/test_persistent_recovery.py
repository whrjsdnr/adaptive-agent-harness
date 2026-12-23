"""SQLite + existing inert engines; no processes, Docker, network or real Agent."""

import json
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from tests.integration.test_mock_workflow import (
    START,
    alter,
    envelope,
    observation,
    pool,
    request,
    review,
)
from tests.integration.test_mock_workflow import prepared as prepared

from adaptive_agent_harness.contracts import ResourceLimits
from adaptive_agent_harness.contracts.mock_workflow import MockWorkflowContext, MockWorkflowPlan
from adaptive_agent_harness.contracts.persistence import PersistentHarnessState
from adaptive_agent_harness.orchestration.recovery import PersistentMockWorkflow
from adaptive_agent_harness.orchestration.state_codec import capture
from adaptive_agent_harness.storage.harness_state import HarnessStateError, SQLiteHarnessStateStore


@pytest.fixture(autouse=True)
def no_execution(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Persistent Mock E2E must not execute processes or use network")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)


@pytest.fixture
def database(tmp_path):
    directory = tmp_path / "private-state"
    directory.mkdir(mode=0o700)
    return directory / "harness.sqlite"


def create(database, **kwargs):
    store = SQLiteHarnessStateStore(database)
    workflow = PersistentMockWorkflow(
        store,
        capacity=ResourceLimits(cpu_cores=4.0, ram_bytes=2 * 2**30),
        availability=pool(),
        start=START,
        **kwargs,
    )
    return store, workflow


def begin(database, prepared, **kwargs):
    store, workflow = create(database, **kwargs)
    req = request(prepared[1])
    key = workflow.submit(req, review(req))
    assert workflow.dispatch_next() == key
    return store, workflow, key, req


def reboot(store):
    path = store.path
    store.close()  # No final checkpoint; same durable boundary as a stopped controller.
    new = SQLiteHarnessStateStore(path)
    return new, PersistentMockWorkflow.resume(new)


@pytest.mark.parametrize("fault", ["DROP_BEFORE", "DROP_ACK"])
def test_retry_audit_failure_outbox_survives_restart(database, prepared, monkeypatch, fault):
    store, workflow, key, _ = begin(database, prepared, transport_faults=(fault,))
    try:
        workflow.advance(60)
        workflow.set_observation(key, observation(workflow, key))
        workflow.tick()
        source = workflow.snapshot(key).schedule.source.source_id
        pending = workflow.scheduler._entries[source].pending
        append = workflow.collector.store.append

        def fail_request(**kwargs):
            if kwargs["code"] == "REQUESTED":
                raise RuntimeError("private fixture failure")
            return append(**kwargs)

        monkeypatch.setattr(workflow.collector.store, "append", fail_request)
        workflow.advance(5)
        state = workflow.tick()[0]
        assert state.schedule.state == "DELIVERY_UNKNOWN"
        assert store.load().schedules[0].pending.digest == pending.digest
        store, workflow = reboot(store)
        restored = workflow.snapshot(key)
        assert restored.execution_status == "UNKNOWN" and restored.queue.reservation_held
        assert restored.schedule.pending_envelope_id == pending.envelope_id
        result = workflow.reconcile_delivery(key, expected_envelope_sha256=pending.digest)
        assert result.status == ("ACK_RECORDED" if fault == "DROP_ACK" else "DELIVERY_UNKNOWN")
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 2
    finally:
        store.close()


def another(plan):
    context = MockWorkflowContext.model_validate(
        {
            **plan.context.model_dump(),
            "workflow_id": uuid4(),
            "run_id": uuid4(),
            "request_id": uuid4(),
            "harness_id": uuid4(),
        }
    )
    return MockWorkflowPlan.model_validate({**plan.model_dump(), "context": context})


def test_restart_e2e_reports_unknown_reservations_and_explicit_exit(database, prepared):
    original = prepared[0].joinpath("app.py").read_bytes()
    store, workflow, key, req = begin(database, prepared)
    workflow.advance(60)
    obs = observation(workflow, key, risk="high")
    workflow.set_observation(key, obs)
    before = workflow.tick()[0]
    assert before.schedule.next_sequence == 2
    assert before.reporting.current_risk == "high"
    assert before.reporting.current_health == "HEALTHY"
    accepted = before.reporting.last_success_at
    report_hash = obs.report.digest
    raw = store.load().model_dump_json()
    assert PersistentHarnessState.model_validate_json(raw).execution_evidence == "SIMULATED"
    store, workflow = reboot(store)
    try:
        after = workflow.snapshot(key)
        assert after.execution_status == after.reporting.host_state == "UNKNOWN"
        assert after.reporting.current_risk == after.reporting.current_health == "UNKNOWN"
        assert after.security_report_id == obs.report.report_id
        assert after.reporting.last_success_at == accepted
        assert after.schedule.state == "HOST_UNKNOWN"
        assert after.schedule.next_sequence == 2
        assert after.queue.reservation_held
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 2.0
        assert (
            workflow.collector.store.reports.get(
                obs.report.report_id, expected=obs.report.binding
            ).digest
            == report_hash
        )
        workflow.advance(1000)
        assert workflow.tick()[0].execution_status == "UNKNOWN"
        assert workflow.dispatch_next() is None
        with pytest.raises(ValueError, match="MOCK_TERMINATION_NOT_CONFIRMED"):
            workflow.complete(key)
        state = workflow.confirm_termination(key, expected_request_sha256=req.digest, exit_code=0)
        assert state.execution_status == "COMPLETED"
        assert not state.queue.reservation_held
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 0
        assert workflow.tick()[0].schedule.state == "STOPPED"
        with pytest.raises(ValueError, match="NOT_PENDING"):
            workflow.confirm_termination(key, expected_request_sha256=req.digest, exit_code=0)
        assert prepared[0].joinpath("app.py").read_bytes() == original
        assert state.context.verification_status == "UNKNOWN"
        assert not state.context.real_execution_authorized
    finally:
        store.close()


def test_fifo_survives_and_waits_for_uncertain_run(database, prepared):
    store, workflow, a, req = begin(database, prepared)
    keys = []
    for _ in range(2):
        r = request(another(prepared[1]))
        keys.append(workflow.submit(r, review(r)))
    waiting = tuple(q.request.request_id for q in workflow.host.queue())
    store, workflow = reboot(store)
    try:
        assert tuple(q.request.request_id for q in workflow.host.queue()) == waiting
        assert workflow.dispatch_next() is None
        workflow.cancel(keys[0])
        assert workflow.snapshot(keys[0]).execution_status == "CANCELLED"
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 2
        workflow.confirm_termination(a, expected_request_sha256=req.digest, exit_code=0)
        assert workflow.dispatch_next() == keys[1]
        assert workflow.snapshot(keys[1]).execution_status == "RUNNING"
    finally:
        store.close()


def test_reserved_restart_can_cancel_without_start(database, prepared):
    store, workflow = create(database)
    req = request(prepared[1])
    key = workflow.submit(req, review(req))
    assert workflow.reserve_next().state == "RESERVED"
    store, workflow = reboot(store)
    try:
        assert workflow.snapshot(key).queue.state == "RESERVED"
        assert workflow.host.list() == ()
        workflow.cancel(key)
        assert workflow.host.resource_snapshot().reservations == {}
    finally:
        store.close()


@pytest.mark.parametrize(
    "fault,expected", [("DROP_ACK", "ACK_RECORDED"), ("DROP_BEFORE", "DELIVERY_UNKNOWN")]
)
def test_ack_loss_pending_survives_and_requires_manual_reconciliation(
    database, prepared, fault, expected
):
    store, workflow, key, _ = begin(database, prepared, transport_faults=(fault,))
    workflow.advance(60)
    workflow.set_observation(key, observation(workflow, key))
    workflow.tick()
    source = workflow.snapshot(key).schedule.source.source_id
    pending = workflow.scheduler._entries[source].pending
    store, workflow = reboot(store)
    try:
        state = workflow.snapshot(key)
        assert state.schedule.state == "DELIVERY_UNKNOWN"
        assert state.schedule.pending_envelope_id == pending.envelope_id
        workflow.advance(5000)
        assert workflow.tick()[0].schedule.state == "DELIVERY_UNKNOWN"
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 2
        result = workflow.reconcile_delivery(key, expected_envelope_sha256=pending.digest)
        assert result.status == expected and not result.automatic_retry
        state = workflow.snapshot(key)
        if fault == "DROP_ACK":
            assert state.schedule.next_sequence == 2
            assert state.schedule.pending_envelope_id is None
            assert state.reporting.last_success_at == START.replace(minute=1)
            assert result.receipt.report_received_at == state.reporting.last_success_at
        else:
            assert state.schedule.next_sequence == 1
            assert state.schedule.pending_envelope_id == pending.envelope_id
            assert result.receipt is None
        assert state.execution_status == "UNKNOWN" and state.queue.reservation_held
        assert state.schedule.next_report_at is None
    finally:
        store.close()


def test_reconciliation_wrong_hash_and_exit_identity_rejected(database, prepared):
    store, workflow, key, req = begin(database, prepared, transport_faults=("DROP_ACK",))
    workflow.advance(60)
    workflow.set_observation(key, observation(workflow, key))
    workflow.tick()
    store, workflow = reboot(store)
    try:
        with pytest.raises(ValueError, match="BINDING_MISMATCH"):
            workflow.reconcile_delivery(key, expected_envelope_sha256="f" * 64)
        with pytest.raises(ValueError, match="BINDING_MISMATCH"):
            workflow.confirm_termination(key, expected_request_sha256="e" * 64, exit_code=0)
        with pytest.raises(ValueError, match="CONFIRMED_EXIT_CODE_REQUIRED"):
            workflow.confirm_termination(key, expected_request_sha256=req.digest, exit_code=True)
        assert workflow.snapshot(key).queue.reservation_held
    finally:
        store.close()


def test_duplicate_receipts_sequence_and_stale_survive_restart(database, prepared):
    store, workflow, key, _ = begin(database, prepared)
    payload = envelope(workflow, key)
    receipt = workflow.receive(payload)
    assert receipt.status == "ACK"
    source = payload.source.source_id
    store, workflow = reboot(store)
    try:
        assert workflow.collector.verify_ack(payload, receipt)
        assert workflow.collector._sources[source].next_sequence == 2
        assert workflow.receive(payload).code == "HOST_NOT_RUNNING"
        assert len(workflow.collector.store.reports) == 1
        assert workflow.snapshot(key).reporting.last_success_at == START
    finally:
        store.close()


def test_failed_database_commit_rolls_back_memory_and_report_audit(database, prepared, monkeypatch):
    store, workflow, key, _ = begin(database, prepared)
    before = store.load()
    real_save = store.save

    def fail(*args, **kwargs):
        raise HarnessStateError("INJECTED_COMMIT_FAILURE")

    monkeypatch.setattr(store, "save", fail)
    with pytest.raises(HarnessStateError):
        workflow.change_period(key, 120)
    monkeypatch.setattr(store, "save", real_save)
    assert store.load() == before
    with pytest.raises(HarnessStateError, match="REOPEN_REQUIRED"):
        workflow.tick()
    store, workflow = reboot(store)
    try:
        assert workflow.snapshot(key).schedule.policy.interval_seconds == 60
        assert workflow.snapshot(key).queue.reservation_held
    finally:
        store.close()


@pytest.mark.parametrize("stage", ["BEFORE_START", "OUTBOX", "BEFORE_ACK"])
def test_crash_at_durable_barriers_preserves_uncertainty(database, prepared, monkeypatch, stage):
    store, workflow = create(database)
    req = request(prepared[1])
    key = workflow.submit(req, review(req))
    real_save = store.save

    class Crash(BaseException):
        pass

    def interrupt(state, *, operation):
        value = real_save(state, operation=operation)
        if operation == stage:
            raise Crash()
        return value

    if stage != "BEFORE_START":
        workflow.dispatch_next()
        workflow.advance(60)
        workflow.set_observation(key, observation(workflow, key))
    monkeypatch.setattr(store, "save", interrupt)
    with pytest.raises(Crash):
        workflow.dispatch_next() if stage == "BEFORE_START" else workflow.tick()
    monkeypatch.setattr(store, "save", real_save)
    store, workflow = reboot(store)
    try:
        state = workflow.snapshot(key)
        assert state.execution_status == "UNKNOWN" and state.queue.reservation_held
        assert workflow.dispatch_next() is None
        if stage != "BEFORE_START":
            assert state.schedule.state == "DELIVERY_UNKNOWN"
            pending = workflow.scheduler._entries[state.schedule.source.source_id].pending
            result = workflow.reconcile_delivery(key, expected_envelope_sha256=pending.digest)
            assert result.status == (
                "ACK_RECORDED" if stage == "BEFORE_ACK" else "DELIVERY_UNKNOWN"
            )
    finally:
        store.close()


def test_source_changed_after_restart_blocks_explicit_dispatch(database, prepared):
    store, workflow = create(database)
    req = request(prepared[1])
    key = workflow.submit(req, review(req))
    store, workflow = reboot(store)
    try:
        prepared[0].joinpath("app.py").write_text("changed = True\n")
        with pytest.raises(ValueError, match="SOURCE_OR_EVIDENCE_CHANGED"):
            workflow.dispatch_next()
        assert workflow.snapshot(key).queue.state == "QUEUED"
        assert workflow.host.resource_snapshot().reservations == {}
    finally:
        store.close()


def test_queue_and_report_registration_atomic_failure(database, prepared, monkeypatch):
    store, workflow = create(database)
    req = request(prepared[1])
    monkeypatch.setattr(
        workflow.scheduler,
        "register",
        lambda *a, **kw: (_ for _ in ()).throw(ValueError("fixture")),
    )
    with pytest.raises(ValueError, match="REGISTRATION_FAILED"):
        workflow.submit(req, review(req))
    try:
        assert workflow.host.queue() == ()
        assert workflow.host.requests() == ()
        assert store.load().workflows == ()
    finally:
        store.close()


def test_cancel_unknown_does_not_fabricate_termination(database, prepared):
    store, workflow, key, _ = begin(database, prepared)
    store, workflow = reboot(store)
    try:
        assert workflow.cancel(key).execution_status == "UNKNOWN"
        assert workflow.cancel(key).queue.reservation_held
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 2
    finally:
        store.close()


def test_schedule_policy_and_stale_latch_persist(database, prepared):
    store, workflow, key, _ = begin(database, prepared)
    workflow.change_period(key, 30)
    workflow.advance(40)
    assert workflow.snapshot(key).reporting.freshness == "STALE"
    store, workflow = reboot(store)
    try:
        state = workflow.snapshot(key)
        assert state.schedule.policy.interval_seconds == 30
        assert state.reporting.freshness == "STALE"
        assert state.reporting.missed_episodes == 1
        assert state.reporting.current_risk == "UNKNOWN"
    finally:
        store.close()


def test_unknown_resource_pool_not_promoted_by_restart(database, prepared):
    store, workflow = create(database)
    req = request(prepared[1])
    key = workflow.submit(req, review(req))
    workflow.update_availability(pool(cpu=None))
    store, workflow = reboot(store)
    try:
        assert workflow.dispatch_next() is None
        assert workflow.snapshot(key).queue.error_code == "RESOURCE_AVAILABILITY_UNKNOWN"
        assert workflow.host.resource_snapshot().reservations == {}
    finally:
        store.close()


def test_completed_restart_and_duplicate_request_preserved(database, prepared):
    store, workflow, key, req = begin(database, prepared)
    workflow.complete(key)
    store, workflow = reboot(store)
    try:
        assert workflow.snapshot(key).execution_status == "COMPLETED"
        assert workflow.host.resource_snapshot().reservations == {}
        with pytest.raises(ValueError, match="DUPLICATE_WORKFLOW"):
            workflow.submit(req, review(req))
    finally:
        store.close()


def test_persisted_bindings_validate_before_any_restore_execution(database, prepared):
    store, workflow, _, _ = begin(database, prepared)
    try:
        data = json.loads(capture(workflow).model_dump_json())
        data["host"]["fifo"] = [str(uuid4())]
        with pytest.raises(ValueError, match="FIFO_ORDER_INVALID"):
            PersistentHarnessState.model_validate(data)
    finally:
        store.close()


def test_serialized_threads_do_not_duplicate_fifo_or_reservations(database, prepared):
    store, workflow = create(database)
    requests = [request(another(prepared[1])) for _ in range(4)]
    try:
        with ThreadPoolExecutor(max_workers=4) as executor:
            keys = list(executor.map(lambda req: workflow.submit(req, review(req)), requests))
        assert len(keys) == len(set(keys)) == 4
        assert [q.sequence for q in workflow.host.queue()] == [1, 2, 3, 4]
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda _: workflow.dispatch_next(), range(4)))
        assert len(workflow.host.resource_snapshot().reservations) == 1
        assert len(store.load().host.reservations) == 1
    finally:
        store.close()


@pytest.mark.parametrize(
    "column,value", [("payload", "{}"), ("digest", "c" * 64), ("previous", "e" * 64)]
)
def test_report_audit_chain_tamper_is_detected(database, prepared, column, value):
    store, workflow, key, _ = begin(database, prepared)
    workflow.receive(envelope(workflow, key))
    store._connection.execute(f"UPDATE audit SET {column}=? WHERE sequence=1", (value,))
    try:
        with pytest.raises(HarnessStateError, match="AUDIT_TAMPERED"):
            store.load()
        with pytest.raises(HarnessStateError):
            workflow.advance(1)
        assert workflow._failed
    finally:
        store.close()


def test_ack_is_not_returned_when_receipt_commit_fails(database, prepared, monkeypatch):
    store, workflow, key, _ = begin(database, prepared)
    workflow.advance(60)
    workflow.set_observation(key, observation(workflow, key))
    real_save = store.save

    def fail_receipt(state, *, operation):
        if operation == "BEFORE_ACK":
            raise HarnessStateError("FIXTURE_ACK_COMMIT_FAILURE")
        return real_save(state, operation=operation)

    monkeypatch.setattr(store, "save", fail_receipt)
    with pytest.raises(HarnessStateError, match="ACK_COMMIT_FAILURE"):
        workflow.tick()
    monkeypatch.setattr(store, "save", real_save)
    persisted = store.load()
    assert not persisted.reports.deliveries and not persisted.reports.reports
    assert persisted.schedules[0].pending is not None
    store, workflow = reboot(store)
    try:
        state = workflow.snapshot(key)
        assert state.schedule.state == "DELIVERY_UNKNOWN"
        assert state.security_report_id is None and state.queue.reservation_held
    finally:
        store.close()


def test_nack_status_and_sequence_failures_are_durable(database, prepared):
    store, workflow, key, _ = begin(database, prepared)
    first = envelope(workflow, key)
    assert workflow.receive(first).status == "ACK"
    assert workflow.receive(first).code == "DELIVERY_DUPLICATE"
    assert workflow.receive(envelope(workflow, key, sequence=1)).code == "SEQUENCE_CONFLICT"
    assert workflow.receive(envelope(workflow, key, sequence=4)).code == "SEQUENCE_GAP"
    workflow.advance(301)
    assert workflow.receive(alter(first, sequence=2, envelope_id=uuid4())).code == "STALE"
    old_audit = workflow.collector.store.audit()
    store, workflow = reboot(store)
    try:
        events = workflow.collector.store.audit()
        assert events[: len(old_audit)] == old_audit
        assert {"SEQUENCE_CONFLICT", "SEQUENCE_GAP", "STALE"} <= {e.code for e in events}
        assert workflow.collector._sources[first.source.source_id].next_sequence == 2
        assert len(workflow.collector.store.reports) == 1
    finally:
        store.close()


def test_cancel_and_period_change_do_not_clear_pending_unknown(database, prepared):
    store, workflow, key, _ = begin(database, prepared, transport_faults=("DROP_BEFORE",))
    workflow.advance(60)
    workflow.set_observation(key, observation(workflow, key))
    workflow.tick()
    store, workflow = reboot(store)
    try:
        before = workflow.snapshot(key).schedule.pending_envelope_id
        workflow.change_period(key, 120)
        workflow.cancel(key)
        workflow.tick()
        state = workflow.snapshot(key)
        assert state.schedule.pending_envelope_id == before
        assert state.schedule.state == "DELIVERY_UNKNOWN"
        assert state.queue.reservation_held and state.execution_status == "UNKNOWN"
    finally:
        store.close()


def test_cancel_during_unconfirmed_start_closes_only_on_explicit_exit(
    database, prepared, monkeypatch
):
    store, workflow = create(database)
    req = request(prepared[1])
    key = workflow.submit(req, review(req))
    real_save = store.save

    class Crash(BaseException):
        pass

    def crash_after_start_intent(state, *, operation):
        result = real_save(state, operation=operation)
        if operation == "BEFORE_START":
            raise Crash()
        return result

    monkeypatch.setattr(store, "save", crash_after_start_intent)
    with pytest.raises(Crash):
        workflow.dispatch_next()
    monkeypatch.setattr(store, "save", real_save)
    store, workflow = reboot(store)
    try:
        assert workflow.snapshot(key).queue.state == "STARTING"
        done = workflow.confirm_termination(key, expected_request_sha256=req.digest, exit_code=0)
        assert done.queue.state == "CANCELLED" and not done.queue.reservation_held
        assert "COMPLETED" not in [e.state for e in done.queue.transitions]
    finally:
        store.close()


def test_new_session_cannot_overwrite_existing_and_resume_requires_snapshot(database):
    store, workflow = create(database)
    try:
        with pytest.raises(HarnessStateError, match="SESSION_ALREADY_BOUND"):
            PersistentMockWorkflow(store)
        with pytest.raises(HarnessStateError, match="SESSION_ALREADY_BOUND"):
            PersistentMockWorkflow.resume(store)
        state = store.load()
        assert state.clock == workflow.clock.now()
    finally:
        store.close()
    fresh_path = database.with_name("empty.sqlite")
    with SQLiteHarnessStateStore(fresh_path) as fresh:
        with pytest.raises(HarnessStateError, match="NO_PERSISTED_SESSION"):
            PersistentMockWorkflow.resume(fresh)


def test_component_mutations_cannot_bypass_persistent_transaction(database, prepared):
    store, workflow, key, _ = begin(database, prepared)
    source = workflow.snapshot(key).schedule.source.source_id
    payload = envelope(workflow, key)
    calls = (
        lambda: workflow.clock.advance(60),
        lambda: workflow.host.cancel(payload.source.binding.request_id),
        lambda: workflow.host.finish(payload.source.binding.run_id, exit_code=0),
        lambda: workflow.host.update_availability(pool(cpu=None)),
        lambda: workflow.scheduler.tick(),
        lambda: workflow.scheduler.change_period(source, 120),
        lambda: workflow.collector.receive(payload),
        lambda: workflow.collector.snapshot(source),
        lambda: workflow.transport.send(payload),
        lambda: workflow.collector.store.append(now=START, source_id=source, code="REQUESTED"),
        lambda: workflow.collector.store.reports.receive(
            payload.payload_json.encode(), expected=payload.source.binding
        ),
    )
    before = store.load()
    try:
        for call in calls:
            with pytest.raises(HarnessStateError, match="FACADE_REQUIRED"):
                call()
        assert store.load() == before
        assert workflow.snapshot(key).execution_status == "RUNNING"
        assert workflow.clock.now() == START
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 2
    finally:
        store.close()


def test_last_nack_is_persisted_with_identity(database, prepared):
    store, workflow, key, _ = begin(database, prepared)
    report = envelope(workflow, key, sequence=3)
    receipt = workflow.receive(report)
    assert receipt.status == "NACK" and receipt.code == "SEQUENCE_GAP"
    saved = store.load().reports.last_receipts[receipt.source_id]
    assert saved == receipt
    store, workflow = reboot(store)
    try:
        assert workflow.collector._last_receipts[receipt.source_id] == receipt
        assert not workflow.collector._ledger
    finally:
        store.close()


def test_state_unknown_cannot_be_elevated_to_real_verified_evidence(database, prepared):
    store, workflow, _, _ = begin(database, prepared)
    try:
        state = capture(workflow)
        for field, value in (
            ("execution_evidence", "MEASURED"),
            ("real_execution_authorized", True),
        ):
            data = state.model_dump(mode="json")
            data[field] = value
            with pytest.raises(ValueError):
                PersistentHarnessState.model_validate(data)
        copied = state.model_copy(update={"real_execution_authorized": True})
        with pytest.raises(ValueError):
            store.save(copied, operation="CHECKPOINT")
        assert not store.load().real_execution_authorized
    finally:
        store.close()


def test_phase7h_selected_mock_candidate_survives_restart(database, prepared):
    from tests.integration.test_mock_optimization import optimize_request

    from adaptive_agent_harness.orchestration.incubation import IncubationEngine

    result = IncubationEngine.adapt_mock(optimize_request(prepared))
    store, workflow = create(database)
    selected = alter(request(result.final_plan), limits=result.final_specification.resource_limits)
    key = workflow.submit_optimized(result, selected, review(selected))
    workflow.dispatch_next()
    assert workflow.host.resource_snapshot().reserved_cpu_cores == 4
    store, workflow = reboot(store)
    try:
        state = workflow.snapshot(key)
        assert state.context == result.final_plan.context
        assert state.queue.request.limits == result.final_specification.resource_limits
        assert state.execution_status == "UNKNOWN" and state.queue.reservation_held
        assert state.context.verification_status == "UNKNOWN"
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 4
        assert not state.real_execution_authorized
    finally:
        store.close()


def test_unreadable_disk_state_preserves_last_verified_reservations_in_memory(database, prepared):
    store, workflow, key, _ = begin(database, prepared)
    database.rename(database.with_suffix(".preserved"))
    database.write_bytes(b"replaced")
    database.chmod(0o600)
    try:
        with pytest.raises(HarnessStateError, match="PATH_CHANGED"):
            workflow.complete(key)
        with pytest.raises(HarnessStateError, match="REOPEN_REQUIRED"):
            workflow.snapshot(key)
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 2
        assert workflow.host.list()[0].state == "UNKNOWN"
        assert database.read_bytes() == b"replaced"
    finally:
        store.close()


def test_reserved_restart_requires_explicit_start_and_records_it(database, prepared):
    store, workflow = create(database)
    req = request(prepared[1])
    key = workflow.submit(req, review(req))
    workflow.reserve_next()
    store, workflow = reboot(store)
    try:
        assert workflow.snapshot(key).execution_status == "RESERVED"
        assert not workflow.host.list()
        assert workflow.start_reserved(key).state == "RUNNING"
        state = workflow.snapshot(key)
        assert state.events[-1].stage == "START" and state.events[-1].evidence == "SIMULATED"
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 2
        assert workflow.complete(key).execution_status == "COMPLETED"
    finally:
        store.close()


def test_delivery_reconciliation_detects_local_receipt_conflict(database, prepared):
    store, workflow, key, _ = begin(database, prepared, transport_faults=("DROP_ACK",))
    workflow.advance(60)
    workflow.set_observation(key, observation(workflow, key))
    workflow.tick()
    state = store.load()
    data = state.model_dump(mode="json")
    changed_id = str(uuid4())
    data["schedules"][0]["pending"]["envelope_id"] = changed_id
    data["schedules"][0]["snapshot"]["pending_envelope_id"] = changed_id
    # Controlled divergent sender state fixture, not mutation of an actual delivered report.
    changed = PersistentHarnessState.model_validate(data)
    store.save(changed, operation="CHECKPOINT")
    store, workflow = reboot(store)
    try:
        schedule = workflow.scheduler._entries[changed.schedules[0].snapshot.source.source_id]
        digest = schedule.pending.digest
        result = workflow.reconcile_delivery(key, expected_envelope_sha256=digest)
        assert result.status == "CONFLICT" and result.receipt is None
        view = workflow.snapshot(key)
        assert view.schedule.state == "DELIVERY_UNKNOWN"
        assert view.schedule.next_sequence == 1 and view.queue.reservation_held
        assert schedule.pending.digest == digest
    finally:
        store.close()


def test_rejected_request_after_recovery_cannot_recreate_live_stop_handle(database, prepared):
    store, workflow, key, req = begin(database, prepared)
    store, workflow = reboot(store)
    try:
        with pytest.raises(ValueError, match="DUPLICATE_WORKFLOW"):
            workflow.submit(req, review(req))
        state = workflow.cancel(key)
        assert state.execution_status == "UNKNOWN" and state.queue.reservation_held
        assert workflow.host.resource_snapshot().reserved_cpu_cores == 2
    finally:
        store.close()
