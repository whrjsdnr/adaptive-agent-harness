"""Persistence adapter for existing Mock engines, not another scheduler/collector.

The private layout is deliberately centralized here and validated with versioned
contracts. Runtime handles/callbacks and raw Agent source/logs are never serialized.
"""

from collections import deque

from adaptive_agent_harness.contracts.persistence import (
    HostCheckpoint,
    PersistentHarnessState,
    ReportCheckpoint,
    StoredDelivery,
    StoredLatestReport,
    StoredMockWorkflow,
    StoredRuntime,
    StoredSchedule,
    StoredSource,
)
from adaptive_agent_harness.orchestration.environments import HostHarnessState
from adaptive_agent_harness.orchestration.mock_workflow import (
    MockHarnessWorkflow,
    _InertHandle,
    _MockMailbox,
    _Workflow,
)
from adaptive_agent_harness.orchestration.reporting import _Schedule, _Source
from adaptive_agent_harness.orchestration.security_reports import SOCRuntimeAdapter
from adaptive_agent_harness.porting.soc_runtime import MockSOCAdapter, UnavailableSOCAdapter
from adaptive_agent_harness.storage.reporting import MemorySecurityReportStore


class _UnconfirmedHandle:
    def start(self):
        raise ValueError("RECOVERED_RUNTIME_CANNOT_RESTART")

    def stop(self):
        return False  # No live handle/liveness/termination proof survives a process restart.


def capture(workflow: MockHarnessWorkflow) -> PersistentHarnessState:
    host, collector, scheduler = workflow.host, workflow.collector, workflow.scheduler
    at = workflow._state_created_at
    return PersistentHarnessState(
        created_at=at,
        clock=workflow.clock.now(),
        max_workflows=workflow._max_workflows,
        max_events=workflow._max_events,
        transport_faults=tuple(workflow.transport._faults),
        management=getattr(workflow, "_central_registry", None),
        host=capture_host(host, at),
        reports=capture_reports(collector, at),
        schedules=capture_schedules(scheduler, at),
        workflows=tuple(
            StoredMockWorkflow(
                created_at=at,
                request=e.request,
                review=e.review,
                validation=e.validation,
                identity=e.identity,
                observation=e.mailbox.adapter._observation,
                events=tuple(e.events),
                registered=e.registered,
            )
            for e in workflow._entries.values()
        ),
    )


def restore(state: PersistentHarnessState, *, recovered: bool) -> MockHarnessWorkflow:
    """Construct only inert objects. No source import, dispatch, provider poll or retry."""
    state = PersistentHarnessState.model_validate_json(state.model_dump_json())
    report_state = state.reports
    memory = MemorySecurityReportStore(
        max_reports=report_state.max_reports, max_audit_events=report_state.max_audit
    )
    workflow = MockHarnessWorkflow(
        capacity=state.host.capacity,
        availability=state.host.availability,
        start=state.clock,
        max_workflows=state.max_workflows,
        max_events=state.max_events,
        max_concurrent=state.host.max_concurrent,
        transport_faults=state.transport_faults,
        store=memory,
    )
    workflow._state_created_at = state.created_at
    workflow._central_registry = state.management
    host, collector, scheduler = workflow.host, workflow.collector, workflow.scheduler
    restore_host(host, state.host, recovered=recovered)
    for entry in state.workflows:
        context = entry.request.plan.context
        mailbox = _MockMailbox()
        mailbox.adapter = MockSOCAdapter(entry.observation)
        workflow._entries[context.workflow_id] = _Workflow(
            entry.request,
            entry.review,
            entry.validation,
            entry.identity,
            mailbox,
            list(entry.events),
            entry.registered,
        )
        queue = host._requests[context.request_id]
        handle = (
            _UnconfirmedHandle()
            if context.run_id in host._states
            and (recovered or host._states[context.run_id].state == "UNKNOWN")
            else _InertHandle(entry.request.behavior)
        )
        if queue.state in ("QUEUED", "RESERVED", "STARTING", "RUNNING"):
            host._queue_handles[context.request_id] = handle
        if context.run_id in host._reservations and context.run_id in host._states:
            host._handles[context.run_id] = handle
    restore_reports(collector, report_state, recovered=recovered)
    mailboxes = {e.identity.source_id: e.mailbox for e in workflow._entries.values()}
    restore_schedules(host, scheduler, state.schedules, mailboxes, recovered=recovered)
    return workflow


def capture_host(host, at) -> HostCheckpoint:
    return HostCheckpoint(
        created_at=at,
        capacity=host.capacity,
        availability=host._availability,
        availability_enforced=host._availability_enforced,
        allow_priority=host.allow_priority,
        host_profile=host._host,
        max_concurrent=host.max_concurrent,
        max_queue_size=host.max_queue_size,
        max_retained_requests=host.max_retained_requests,
        requests=tuple(host._requests.values()),
        fifo=tuple(host._queue),
        reservations=dict(host._reservations),
        runtimes=tuple(
            StoredRuntime(created_at=at, **vars(state)) for state in host._states.values()
        ),
    )


def capture_reports(collector, at) -> ReportCheckpoint:
    store = collector.store
    return ReportCheckpoint(
        created_at=at,
        max_reports=store.reports._max_reports,
        max_audit=store._max_audit,
        max_sources=collector._max_sources,
        max_deliveries=collector._max_deliveries,
        max_age=collector._max_age,
        last_clock=collector._last_clock,
        sources=tuple(
            StoredSource(
                created_at=at,
                identity=s.identity,
                policy=s.policy,
                active_since=s.active_since,
                last_host=s.last_host,
                last_soc=s.last_soc,
                stale=s.stale,
                missed=s.missed,
                next_sequence=s.next_sequence,
                observation=s.adapter._latest,
                observed_at=s.adapter._observed_at,
                last_generated=s.adapter._last_generated,
                terminal=s.adapter._terminal,
            )
            for s in collector._sources.values()
        ),
        reports=tuple(store.reports._reports.values()),
        audit=tuple(store._audit),
        accepted_at=dict(store._accepted_at),
        latest=tuple(
            StoredLatestReport(
                created_at=at, source_id=key, report_id=report.report_id, accepted_at=accepted
            )
            for key, (report, accepted) in store._latest.items()
        ),
        deliveries=tuple(
            StoredDelivery(created_at=at, envelope_sha256=digest, receipt=receipt)
            for digest, receipt in collector._ledger.values()
        ),
        last_receipts=dict(collector._last_receipts),
    )


def capture_schedules(scheduler, at) -> tuple[StoredSchedule, ...]:
    return tuple(
        StoredSchedule(created_at=at, snapshot=scheduler.snapshot(key), pending=s.pending)
        for key, s in scheduler._entries.items()
    )


def restore_host(host, saved: HostCheckpoint, *, recovered: bool) -> None:
    host.allow_priority = saved.allow_priority
    host._host, host.max_concurrent = saved.host_profile, saved.max_concurrent
    host.max_queue_size, host.max_retained_requests = (
        saved.max_queue_size,
        saved.max_retained_requests,
    )
    host._availability_enforced = saved.availability_enforced
    host._requests = {q.request.request_id: q for q in saved.requests}
    host._by_run = {q.request.run_id: q.request.request_id for q in saved.requests}
    host._queue = deque(saved.fifo)
    host._reservations = dict(saved.reservations)
    host._states = {
        r.run_id: HostHarnessState(
            r.run_id,
            "UNKNOWN" if recovered and r.state in ("STARTING", "RUNNING", "UNKNOWN") else r.state,
            r.limits,
            r.error_code
            if r.error_code
            else "RECOVERY_REQUIRED"
            if recovered and r.run_id in saved.reservations
            else None,
            r.exit_code,
        )
        for r in saved.runtimes
    }
    for q in saved.requests:
        if q.state in ("QUEUED", "RESERVED", "STARTING", "RUNNING"):
            handle = _UnconfirmedHandle()
            host._queue_handles[q.request.request_id] = handle
            if q.request.run_id in host._states:
                host._handles[q.request.run_id] = handle


def restore_reports(collector, report_state: ReportCheckpoint, *, recovered: bool) -> None:
    host = collector.host
    memory = collector.store
    memory.reports._reports = {r.report_id: r for r in report_state.reports}
    memory._audit = list(report_state.audit)
    memory._accepted_at = dict(report_state.accepted_at)
    memory._latest = {
        r.source_id: (memory.reports._reports[r.report_id], r.accepted_at)
        for r in report_state.latest
    }
    collector._max_sources, collector._max_deliveries = (
        report_state.max_sources,
        report_state.max_deliveries,
    )
    collector._max_age, collector._last_clock = report_state.max_age, report_state.last_clock
    collector._ledger = {
        (d.receipt.source_id, d.receipt.sequence): (d.envelope_sha256, d.receipt)
        for d in report_state.deliveries
    }
    collector._envelope_ids = {d.receipt.envelope_id for d in report_state.deliveries}
    collector._last_receipts = dict(report_state.last_receipts)
    for source in report_state.sources:
        adapter = SOCRuntimeAdapter(
            host,
            source.identity.binding,
            UnavailableSOCAdapter(),
            receiver=memory.reports,
            max_age_seconds=report_state.max_age,
        )
        adapter._latest = None if recovered else source.observation
        adapter._observed_at = None if recovered else source.observed_at
        adapter._last_generated, adapter._terminal = source.last_generated, source.terminal
        collector._sources[source.identity.source_id] = _Source(
            source.identity,
            source.policy,
            adapter,
            source.active_since,
            source.last_host,
            source.last_soc,
            source.stale,
            source.missed,
            source.next_sequence,
        )


def restore_schedules(host, scheduler, schedules, providers, *, recovered: bool) -> None:
    for schedule in schedules:
        s, pending = schedule.snapshot, schedule.pending
        active_unknown = host._states.get(s.source.binding.run_id)
        active_unknown = active_unknown is not None and active_unknown.state == "UNKNOWN"
        scheduler._entries[s.source.source_id] = _Schedule(
            identity=s.source,
            provider=providers.get(s.source.source_id, UnavailableSOCAdapter()),
            policy=s.policy,
            next_report=None if recovered and pending else s.next_report_at,
            state="DELIVERY_UNKNOWN"
            if recovered and pending
            else "HOST_UNKNOWN"
            if recovered and active_unknown
            else s.state,
            requested_at=s.requested_at,
            attempted_at=s.last_attempt_at,
            success_at=s.last_success_at,
            retry_at=None if recovered else s.retry_at,
            attempts=s.attempts,
            sequence=s.next_sequence,
            pending=pending,
            error=s.last_error,
        )
