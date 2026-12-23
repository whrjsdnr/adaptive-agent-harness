"""Single-host multi-Harness Mock integration; no process, network, SOC or Docker."""

import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from tests.integration.test_mock_workflow import (
    START,
    alter,
    bind,
    envelope,
    observation,
    pool,
    request,
    review,
)
from tests.integration.test_mock_workflow import prepared as prepared
from tests.integration.test_persistent_recovery import another

from adaptive_agent_harness.contracts import ResourceLimits, known
from adaptive_agent_harness.contracts.management import ManagedHostSnapshot
from adaptive_agent_harness.contracts.mock_workflow import MockHarnessBehavior
from adaptive_agent_harness.contracts.persistence import PersistentHarnessState
from adaptive_agent_harness.orchestration.management import CentralHarnessManager
from adaptive_agent_harness.orchestration.recovery import PersistentMockWorkflow
from adaptive_agent_harness.storage.harness_state import HarnessStateError, SQLiteHarnessStateStore


@pytest.fixture(autouse=True)
def no_process_or_network(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("Central Mock management cannot execute a process or use network")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(subprocess, "run", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)


@pytest.fixture
def database(tmp_path):
    folder = tmp_path / "central-state"
    folder.mkdir(mode=0o700)
    return folder / "central.sqlite"


def central(database, **kwargs):
    store = SQLiteHarnessStateStore(database)
    manager = CentralHarnessManager(
        store,
        host_id=uuid4(),
        capacity=kwargs.pop("capacity", ResourceLimits(cpu_cores=4.0, ram_bytes=2 * 2**30)),
        availability=kwargs.pop("availability", pool()),
        start=START,
        max_concurrent=kwargs.pop("max_concurrent", 2),
        **kwargs,
    )
    return store, manager


def register(manager, req, *, budget=None):
    context = req.plan.context
    return manager.register_harness(
        harness_id=context.harness_id,
        agent_id=context.agent_id,
        resource_budget=budget or req.limits,
    )


def add(manager, plan, **kwargs):
    req = request(plan, **kwargs)
    register(manager, req)
    return manager.submit(req, review(req)), req


def restart(store):
    path = store.path
    store.close()
    store = SQLiteHarnessStateStore(path)
    return store, CentralHarnessManager.resume(store)


def test_registry_multiple_unknown_details_host_and_audit(database, prepared):
    store, manager = central(database)
    try:
        first, second = request(prepared[1]), request(another(prepared[1]))
        registrations = [register(manager, r) for r in (first, second)]
        rows = manager.list_harnesses()
        assert [r.registration for r in rows] == registrations
        assert all(row.execution_status == "UNKNOWN" for row in rows)
        assert all(not row.reservations and row.latest_security_report is None for row in rows)
        assert (
            len(manager.unknown_harnesses()) == len(manager.unknown_harnesses(axis="SECURITY")) == 2
        )
        host_id = registrations[0].host_id
        status = manager.host_status(host_id)
        assert status.resources.max_concurrent == 2
        assert status.state_counts["UNKNOWN"] == status.risk_counts["UNKNOWN"] == 2
        assert status.resources.reservations == {}
        assert len(manager.recent_audit()) == 2
        assert all(e.code == "HARNESS_REGISTERED" for e in manager.recent_audit())
        assert (
            manager.recent_audit(harness_id=registrations[0].harness_id)[0].agent_id
            == first.plan.context.agent_id
        )
        assert ManagedHostSnapshot.model_validate_json(status.model_dump_json()) == status
        assert not status.real_execution_authorized and status.verification_status == "UNKNOWN"
    finally:
        store.close()


def test_duplicate_registration_and_registry_limit(database, prepared):
    store, manager = central(database, max_harnesses=1)
    try:
        req = request(prepared[1])
        register(manager, req)
        with pytest.raises(ValueError, match="REGISTRY_CAPACITY|DUPLICATE_HARNESS"):
            register(manager, req)
        with pytest.raises(ValueError, match="REGISTRY_CAPACITY"):
            register(manager, request(another(prepared[1])))
        assert len(manager.list_harnesses()) == len(manager.recent_audit()) == 1
    finally:
        store.close()


def test_multi_harness_fifo_shared_pool_cancellation_and_completion(database, prepared):
    store, manager = central(database)
    try:
        a, ra = add(manager, prepared[1])
        b, rb = add(manager, another(prepared[1]))
        c, rc = add(manager, another(prepared[1]))
        host_id = manager.list_harnesses()[0].registration.host_id
        assert manager.dispatch_next() == a
        assert manager.dispatch_next() == b
        assert manager.dispatch_next() is None
        state = manager.host_status(host_id)
        assert state.state_counts["RUNNING"] == 2 and state.state_counts["QUEUED"] == 1
        assert state.resources.reserved_cpu_cores == 4
        assert state.resources.reserved_ram_bytes == 2 * 2**30
        assert state.fifo_request_ids == (rc.plan.context.request_id,)
        assert set(manager.harness_status(ra.plan.context.harness_id).reservations) == {
            ra.plan.context.run_id
        }
        assert manager.cancel(a).execution_status == "CANCELLED"
        assert manager.dispatch_next() == c
        manager.complete(b)
        manager.complete(c)
        assert manager.host_status(host_id).resources.reservations == {}
        assert manager.harness_status(rb.plan.context.harness_id).execution_status == "COMPLETED"
        assert [q.sequence for q in manager.host.requests()] == [1, 2, 3]
    finally:
        store.close()


def test_head_resource_wait_does_not_allow_small_harness_to_bypass_fifo(database, prepared):
    store, manager = central(database, max_concurrent=3)
    try:
        manager.update_availability(pool(cpu=3.0))
        a, _ = add(manager, prepared[1])
        b, _ = add(manager, another(prepared[1]))
        small = manager.plan(
            prepared[0],
            prepared[1].target,
            operational_requirements=alter(
                prepared[1].agent.requirements,
                min_cpu_cores=known(1, "explicit small Mock requirement"),
            ),
        )
        small_request = alter(
            request(bind(small)), limits=ResourceLimits(cpu_cores=1.0, ram_bytes=2**30)
        )
        register(manager, small_request)
        c = manager.submit(small_request, review(small_request))
        manager.dispatch_next()
        assert manager.dispatch_next() is None
        assert [q.request.request_id for q in manager.host.queue()] == [
            manager._entries[b].request.plan.context.request_id,
            small_request.plan.context.request_id,
        ]
        manager.update_availability(pool())
        assert manager.dispatch_next() == b
        assert manager.dispatch_next() is None
        manager.complete(a)
        assert manager.dispatch_next() == c
    finally:
        store.close()


@pytest.mark.parametrize("field,limit", [("cpu_cores", 1.0), ("ram_bytes", 2**29)])
def test_per_harness_budget_cannot_be_exceeded(database, prepared, field, limit):
    store, manager = central(database)
    try:
        req = request(prepared[1])
        budget = alter(req.limits, **{field: limit})
        register(manager, req, budget=budget)
        with pytest.raises(ValueError, match="HARNESS_RESOURCE_BUDGET_EXCEEDED"):
            manager.submit(req, review(req))
        assert not manager.host.requests() and not manager.host.resource_snapshot().reservations
    finally:
        store.close()


def test_unregistered_and_wrong_agent_cannot_submit(database, prepared):
    store, manager = central(database)
    try:
        req = request(prepared[1])
        with pytest.raises(ValueError, match="NOT_REGISTERED"):
            manager.submit(req, review(req))
        manager.register_harness(
            harness_id=req.plan.context.harness_id, agent_id=uuid4(), resource_budget=req.limits
        )
        with pytest.raises(ValueError, match="AGENT_BINDING_MISMATCH"):
            manager.submit(req, review(req))
        assert not manager.host.requests()
    finally:
        store.close()


def test_per_harness_reports_and_duplicates_count_only_once(database, prepared):
    store, manager = central(database)
    try:
        a, ra = add(manager, prepared[1])
        b, rb = add(manager, another(prepared[1]))
        register(manager, request(another(prepared[1])))
        manager.dispatch_next()
        manager.dispatch_next()
        manager.advance(60)
        obs_a, obs_b = observation(manager, a, risk="high"), observation(manager, b, risk="low")
        manager.set_observation(a, obs_a)
        manager.set_observation(b, obs_b)
        manager.tick()
        host_id = manager.harness_status(ra.plan.context.harness_id).registration.host_id
        state = manager.host_status(host_id)
        assert (
            state.risk_counts["high"]
            == state.risk_counts["low"]
            == state.risk_counts["UNKNOWN"]
            == 1
        )
        assert state.freshness_counts["FRESH"] == 2
        assert state.health_counts["HEALTHY"] == 2
        manager.advance(10)
        duplicate = envelope(manager, a, sequence=2, obs=obs_a)
        assert manager.receive(duplicate).code == "REPORT_DUPLICATE"
        assert manager.receive(duplicate).code == "DELIVERY_DUPLICATE"
        assert manager.host_status(host_id).risk_counts == state.risk_counts
        row = manager.harness_status(ra.plan.context.harness_id)
        assert (
            row.latest_security_report.digest == obs_a.report.digest
            and row.last_report_at == START.replace(minute=1)
        )
        assert row.latest_report_is_current_run
        assert row.latest_security_report.policy_status.write_status == "WRITE_DENIED"
        assert row.latest_security_report.policy_status.restricted_response == "UNKNOWN"
        assert len(manager.collector.store.reports) == 2
        assert len(manager.harness_status(rb.plan.context.harness_id).reservations) == 1
        with pytest.raises(ValueError, match="BINDING_MISMATCH"):
            manager.set_observation(b, obs_a)
    finally:
        store.close()


def test_stale_missing_reports_are_not_risk_events_or_resource_releases(database, prepared):
    store, manager = central(database)
    try:
        a, ra = add(manager, prepared[1])
        b, rb = add(manager, another(prepared[1]))
        manager.dispatch_next()
        manager.dispatch_next()
        manager.advance(60)
        manager.set_observation(a, observation(manager, a, risk="high"))
        manager.tick()
        manager.advance(6)
        unknown = manager.harness_status(rb.plan.context.harness_id)
        assert unknown.report_freshness == "STALE" and unknown.current_risk == "UNKNOWN"
        assert unknown.missed_episodes == 1 and unknown.latest_security_report is None
        assert manager.harness_status(ra.plan.context.harness_id).current_risk == "high"
        manager.advance(60)
        row = manager.harness_status(ra.plan.context.harness_id)
        assert row.report_freshness == "STALE" and row.current_risk == "UNKNOWN"
        assert row.latest_security_report.overall_risk == "high"
        assert row.last_report_at == START.replace(minute=1)
        host = manager.host_status(row.registration.host_id)
        assert host.freshness_counts["STALE"] == host.risk_counts["UNKNOWN"] == 2
        assert host.resources.reserved_cpu_cores == 4
        assert len(manager.unknown_harnesses(axis="SECURITY")) == 2
        assert manager.unknown_harnesses(axis="EXECUTION") == ()
    finally:
        store.close()


def test_restart_keeps_registry_reports_fifo_and_unknown_reservations(database, prepared):
    store, manager = central(database)
    a, ra = add(manager, prepared[1])
    b, rb = add(manager, another(prepared[1]))
    c, rc = add(manager, another(prepared[1]))
    extra = request(another(prepared[1]))
    register(manager, extra)
    manager.dispatch_next()
    manager.dispatch_next()
    manager.advance(60)
    manager.set_observation(a, observation(manager, a, risk="high"))
    manager.tick()
    before = manager.harness_status(ra.plan.context.harness_id)
    host_id = before.registration.host_id
    store, manager = restart(store)
    try:
        state = manager.host_status(host_id)
        assert state.resources.max_concurrent == 2
        assert state.state_counts["UNKNOWN"] == 3 and state.state_counts["QUEUED"] == 1
        assert state.risk_counts["UNKNOWN"] == 4
        assert len(state.resources.reservations) == 2
        assert (
            manager.harness_status(ra.plan.context.harness_id).latest_security_report
            == before.latest_security_report
        )
        assert (
            manager.harness_status(ra.plan.context.harness_id).last_report_at
            == before.last_report_at
        )
        assert manager.dispatch_next() is None
        with pytest.raises(ValueError, match="DUPLICATE_HARNESS"):
            register(manager, ra)
        assert manager.cancel(b).execution_status == "UNKNOWN"
        assert manager.host_status(host_id).resources.reserved_cpu_cores == 4
        manager.confirm_termination(a, expected_request_sha256=ra.digest, exit_code=0)
        assert manager.dispatch_next() == c
        assert manager.harness_status(rb.plan.context.harness_id).execution_status == "UNKNOWN"
        assert manager.harness_status(rc.plan.context.harness_id).execution_status == "RUNNING"
    finally:
        store.close()


def test_same_harness_cannot_have_overlapping_runs_or_reuse_old_risk(database, prepared):
    store, manager = central(database)
    try:
        a, ra = add(manager, prepared[1])
        manager.dispatch_next()
        next_plan = another(prepared[1])
        next_plan = alter(
            next_plan, context=alter(next_plan.context, harness_id=ra.plan.context.harness_id)
        )
        rb = request(next_plan)
        with pytest.raises(ValueError, match="HARNESS_ALREADY_ACTIVE"):
            manager.submit(rb, review(rb))
        manager.advance(60)
        manager.set_observation(a, observation(manager, a, risk="low"))
        manager.tick()
        manager.complete(a)
        b = manager.submit(rb, review(rb))
        manager.dispatch_next()
        row = manager.harness_status(ra.plan.context.harness_id)
        assert row.workflow_ids == (a, b) and row.execution_status == "RUNNING"
        assert (
            row.latest_security_report.overall_risk == "low"
            and not row.latest_report_is_current_run
        )
        assert row.current_risk == "UNKNOWN" and row.report_freshness == "UNKNOWN"
        host = manager.host_status(row.registration.host_id)
        assert sum(host.risk_counts.values()) == 1 and host.risk_counts["UNKNOWN"] == 1
    finally:
        store.close()


def test_central_registry_and_registration_audit_commit_atomically(database, prepared, monkeypatch):
    store, manager = central(database)
    try:
        before = store.load()
        real = store.save
        monkeypatch.setattr(
            store,
            "save",
            lambda *a, **kw: (_ for _ in ()).throw(HarnessStateError("FIXTURE_COMMIT_FAILED")),
        )
        with pytest.raises(HarnessStateError):
            register(manager, request(prepared[1]))
        monkeypatch.setattr(store, "save", real)
        assert store.load() == before
        assert manager._central_registry.registrations == ()
        assert manager.collector.store.audit() == ()
    finally:
        store.close()


def test_audit_tampering_prevents_central_view_and_recovery(database, prepared):
    store, manager = central(database)
    add(manager, prepared[1])
    manager.dispatch_next()
    host_id = manager.list_harnesses()[0].registration.host_id
    store._connection.execute("UPDATE audit SET digest=? WHERE sequence=1", ("f" * 64,))
    try:
        with pytest.raises(HarnessStateError, match="AUDIT_TAMPERED"):
            manager.host_status(host_id)
        assert manager.host.resource_snapshot().reserved_cpu_cores == 2
    finally:
        store.close()
    with pytest.raises(HarnessStateError, match="AUDIT_TAMPERED"):
        SQLiteHarnessStateStore(database)


def test_registry_tamper_and_budget_binding_are_rejected(database, prepared):
    store, manager = central(database)
    add(manager, prepared[1])
    try:
        data = store.load().model_dump(mode="json")
        data["management"]["registrations"][0]["agent_id"] = str(uuid4())
        with pytest.raises(ValueError, match="REGISTRY_AUDIT_MISMATCH"):
            PersistentHarnessState.model_validate(data)
    finally:
        store.close()


def test_wrong_manager_cannot_load_central_db_and_old_db_not_implicitly_upgraded(database):
    store, _ = central(database)
    store.close()
    with SQLiteHarnessStateStore(database) as store:
        with pytest.raises(HarnessStateError, match="CENTRAL_MANAGER_REQUIRED"):
            PersistentMockWorkflow.resume(store)
        assert CentralHarnessManager.resume(store).list_harnesses() == ()
    legacy_path = database.with_name("legacy.sqlite")
    with SQLiteHarnessStateStore(legacy_path) as store:
        PersistentMockWorkflow(
            store,
            capacity=ResourceLimits(cpu_cores=4.0, ram_bytes=2 * 2**30),
            availability=pool(),
            start=START,
        )
    with SQLiteHarnessStateStore(legacy_path) as store:
        before = store.load()
        with pytest.raises(HarnessStateError, match="NO_IMPLICIT_UPGRADE"):
            CentralHarnessManager.resume(store)
        assert store.load() == before
        assert not PersistentMockWorkflow.resume(store).host.requests()


@pytest.mark.parametrize("query", ["host", "list", "audit"])
def test_unknown_host_is_not_silently_treated_as_local(database, query):
    store, manager = central(database)
    try:
        with pytest.raises(ValueError, match="UNKNOWN_MANAGED_HOST"):
            if query == "host":
                manager.host_status(uuid4())
            elif query == "list":
                manager.list_harnesses(host_id=uuid4())
            else:
                manager.recent_audit(host_id=uuid4())
    finally:
        store.close()


def test_concurrent_duplicate_registration_is_serialized(database, prepared):
    store, manager = central(database)
    req = request(prepared[1])

    def once(_):
        try:
            register(manager, req)
            return "REGISTERED"
        except ValueError:
            return "DUPLICATE"

    try:
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(once, range(4)))
        assert results.count("REGISTERED") == 1 and results.count("DUPLICATE") == 3
        assert len(manager.list_harnesses()) == len(manager.recent_audit()) == 1
    finally:
        store.close()


def test_ram_exhaustion_waits_even_with_available_cpu(database, prepared):
    store, manager = central(
        database,
        max_concurrent=3,
        capacity=ResourceLimits(cpu_cores=8.0, ram_bytes=2 * 2**30),
        availability=pool(cpu=8.0),
    )
    try:
        a, _ = add(manager, prepared[1])
        b, _ = add(manager, another(prepared[1]))
        c, _ = add(manager, another(prepared[1]))
        manager.dispatch_next()
        manager.dispatch_next()
        assert manager.host.resource_snapshot().remaining_cpu_cores == 4
        assert manager.host.resource_snapshot().remaining_ram_bytes == 0
        assert manager.dispatch_next() is None
        manager.complete(a)
        assert manager.dispatch_next() == c
        assert manager.snapshot(b).execution_status == "RUNNING"
    finally:
        store.close()


def test_unknown_pool_is_not_counted_as_available_after_registration(database, prepared):
    store, manager = central(database)
    try:
        key, req = add(manager, prepared[1])
        manager.update_availability(pool(cpu=None))
        assert manager.dispatch_next() is None
        row = manager.harness_status(req.plan.context.harness_id)
        assert row.execution_status == "QUEUED" and not row.reservations
        assert row.current_workflow.queue.error_code == "RESOURCE_AVAILABILITY_UNKNOWN"
        assert manager.snapshot(key).execution_status == "QUEUED"
    finally:
        store.close()


def test_unconfirmed_stop_failure_and_queue_cancel_preserve_other_reservations(database, prepared):
    store, manager = central(database)
    try:
        a, ra = add(manager, prepared[1], behavior=MockHarnessBehavior(stop_confirmed=False))
        b, rb = add(manager, another(prepared[1]))
        c, rc = add(manager, another(prepared[1]))
        manager.dispatch_next()
        manager.dispatch_next()
        assert manager.cancel(a).execution_status == "UNKNOWN"
        assert manager.cancel(c).execution_status == "CANCELLED"
        assert manager.dispatch_next() is None
        rows = {r.registration.harness_id: r for r in manager.list_harnesses()}
        assert (
            rows[ra.plan.context.harness_id].reservations
            and rows[rb.plan.context.harness_id].reservations
        )
        assert not rows[rc.plan.context.harness_id].reservations
        assert manager.host.resource_snapshot().reserved_cpu_cores == 4
        manager.complete(b, exit_code=2)
        assert manager.harness_status(rb.plan.context.harness_id).execution_status == "FAILED"
        assert manager.host.resource_snapshot().reserved_cpu_cores == 2
    finally:
        store.close()


def test_failed_start_cannot_release_other_harness_reservation(database, prepared):
    store, manager = central(database)
    try:
        a, _ = add(manager, prepared[1])
        b, rb = add(manager, another(prepared[1]), behavior=MockHarnessBehavior(start_fails=True))
        manager.dispatch_next()
        assert manager.dispatch_next() == b
        assert manager.harness_status(rb.plan.context.harness_id).execution_status == "FAILED"
        assert manager.snapshot(a).execution_status == "RUNNING"
        assert manager.host.resource_snapshot().reserved_cpu_cores == 2
    finally:
        store.close()


@pytest.mark.parametrize("limit", [0, -1, 513, True])
def test_audit_query_is_bounded(database, limit):
    store, manager = central(database)
    try:
        with pytest.raises(ValueError, match="AUDIT_QUERY_LIMIT"):
            manager.recent_audit(limit=limit)
    finally:
        store.close()


def test_audit_is_newest_first_and_harness_scoped(database, prepared):
    store, manager = central(database)
    try:
        a, ra = add(manager, prepared[1])
        b, rb = add(manager, another(prepared[1]))
        manager.dispatch_next()
        manager.dispatch_next()
        manager.advance(60)
        manager.set_observation(a, observation(manager, a, risk="high"))
        manager.tick()
        selected = manager.recent_audit(harness_id=rb.plan.context.harness_id)
        own_source = manager._entries[b].identity.source_id
        assert all(
            e.harness_id == rb.plan.context.harness_id or e.source_id == own_source
            for e in selected
        )
        events = manager.recent_audit(limit=3)
        assert len(events) == 3 and [e.sequence for e in events] == sorted(
            [e.sequence for e in events], reverse=True
        )
        assert ra.plan.context.harness_id != rb.plan.context.harness_id
    finally:
        store.close()


def test_selected_phase7h_candidate_still_requires_explicit_registration_and_review(
    database, prepared
):
    from tests.integration.test_mock_optimization import optimize_request

    from adaptive_agent_harness.orchestration.incubation import IncubationEngine

    result = IncubationEngine.adapt_mock(optimize_request(prepared))
    selected = alter(request(result.final_plan), limits=result.final_specification.resource_limits)
    store, manager = central(database)
    try:
        with pytest.raises(ValueError, match="NOT_REGISTERED"):
            manager.submit_optimized(result, selected, review(selected))
        register(manager, selected)
        with pytest.raises(ValueError, match="REVIEW_MISMATCH"):
            manager.submit_optimized(result, selected, review(request(prepared[1])))
        key = manager.submit_optimized(result, selected, review(selected))
        assert manager.dispatch_next() == key
        row = manager.harness_status(selected.plan.context.harness_id)
        assert row.registration.resource_budget == result.final_specification.resource_limits
        assert row.current_workflow.context == result.final_plan.context
        assert row.verification_status == "UNKNOWN" and not row.real_execution_authorized
    finally:
        store.close()


def test_reported_soc_failure_does_not_fabricate_host_exit(database, prepared):
    store, manager = central(database)
    try:
        key, req = add(manager, prepared[1])
        manager.dispatch_next()
        manager.advance(60)
        manager.set_observation(key, observation(manager, key, lifecycle="FAILED"))
        manager.tick()
        row = manager.harness_status(req.plan.context.harness_id)
        assert row.execution_status == "RUNNING" and row.current_health == "FAILED"
        assert (
            row.current_risk == "UNKNOWN" and row.current_workflow.reporting.soc_state == "FAILED"
        )
        assert row.current_workflow.reporting.execution_state == "UNKNOWN"
        assert row.reservations
        assert manager.host.resource_snapshot().reserved_cpu_cores == 2
    finally:
        store.close()


def test_registration_budget_above_host_is_rejected_atomically(database, prepared):
    store, manager = central(database)
    try:
        req = request(prepared[1])
        with pytest.raises(ValueError, match="REGISTRY_BUDGET_EXCEEDS_HOST"):
            register(manager, req, budget=ResourceLimits(cpu_cores=5.0, ram_bytes=2**30))
        with pytest.raises(ValueError, match="REGISTRY_BUDGET_EXCEEDS_HOST"):
            register(manager, req, budget=ResourceLimits(cpu_cores=2.0, ram_bytes=3 * 2**30))
        assert manager.list_harnesses() == () and manager.recent_audit() == ()
        assert not manager.host.requests()
    finally:
        store.close()
