"""Virtual-clock collection and local delivery, without any real SOC/process/network."""

import hashlib
import json
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts import EvidenceKind, ResourceLimits, known
from adaptive_agent_harness.contracts.reporting import (
    ReportCollectionPolicy,
    ReportDeliveryReceipt,
    ReportEnvelope,
    ReportSourceIdentity,
)
from adaptive_agent_harness.contracts.scheduling import (
    HarnessQueueRequest,
    HostResourceAvailability,
)
from adaptive_agent_harness.contracts.security_report import (
    AssessmentSummary,
    ReportEvidenceReference,
    SecurityReport,
    SOCBinding,
    SOCObservation,
)
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.orchestration.reporting import (
    CentralReportCollector,
    PeriodicReportScheduler,
)
from adaptive_agent_harness.porting.soc_runtime import MockSOCAdapter, SOCObservationUnavailable
from adaptive_agent_harness.runtime.report_transport import InMemoryReportTransport
from adaptive_agent_harness.storage.reporting import MemorySecurityReportStore

START = datetime(2026, 10, 16, tzinfo=UTC)
REVISION = "e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b"


@pytest.fixture(autouse=True)
def prohibit_network_and_processes(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Report fixtures must not invoke network or subprocess")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)


def alter(model, **changes):
    return type(model).model_validate({**model.model_dump(), **changes})


class Clock:
    value = START

    def now(self):
        return self.value

    def at(self, seconds):
        self.value = START + timedelta(seconds=seconds)


class Handle:
    def __init__(self, stop=True):
        self.starts = self.stops = 0
        self.confirm_stop = stop

    def start(self):
        self.starts += 1

    def stop(self):
        self.stops += 1
        return self.confirm_stop


class Source:
    """Explicitly simulated report production; detection cadence is independent."""

    def __init__(self, identity, clock):
        self.identity, self.clock = identity, clock
        self.calls = 0
        self.detection_period = 7
        self.risk = "UNKNOWN"
        self.lifecycle = "RUNNING"
        self.failure = None
        self.fixed = None

    def observe(self):
        self.calls += 1
        if self.failure is not None:
            raise self.failure
        if self.fixed is not None:
            return self.fixed
        binding, now = self.identity.binding, self.clock.now()
        report = SecurityReport(
            report_id=uuid4(),
            binding=binding,
            agent_id=binding.agent_id,
            harness_id=binding.harness_id,
            generated_at=now,
            reporting_period_start=now,
            reporting_period_end=now,
            execution_evidence="SIMULATED",
            agent_health={"FAILED": "FAILED", "EXITED": "STOPPED", "UNKNOWN": "UNKNOWN"}.get(
                self.lifecycle, "HEALTHY"
            ),
        )
        if self.risk != "UNKNOWN":
            assessment_id = uuid4()
            ref = ReportEvidenceReference(
                reference_id=uuid4(),
                agent_id=binding.agent_id,
                run_id=binding.run_id,
                source_record_id=assessment_id,
                source_sha256="b" * 64,
                kind="ASSESSMENT",
                evidence="SIMULATED",
            )
            report = alter(
                report,
                overall_risk=self.risk,
                evidence_references=(ref,),
                assessment_summary=AssessmentSummary(
                    status="REPORTED",
                    assessment_id=assessment_id,
                    risk=self.risk,
                    evidence_references=(ref.reference_id,),
                ),
            )
        return MockSOCAdapter(SOCObservation(report=report, runtime_state=self.lifecycle)).observe()


def case(
    *,
    faults=(),
    policy=None,
    store=None,
    max_sources=64,
    max_deliveries=1024,
    state="RUNNING",
    stop=True,
):
    clock = Clock()
    host = HostHarnessManager(
        ResourceLimits(cpu_cores=2.0, ram_bytes=1024),
        max_concurrent=2,
        availability=HostResourceAvailability(
            cpu_cores=known(2.0, "Mock pool", EvidenceKind.SIMULATED),
            ram_bytes=known(1024, "Mock pool", EvidenceKind.SIMULATED),
        ),
    )
    collector = CentralReportCollector(
        host, clock, store=store, max_sources=max_sources, max_deliveries=max_deliveries
    )
    transport = InMemoryReportTransport(collector, clock, faults=faults)
    scheduler = PeriodicReportScheduler(collector, transport)
    result = SimpleNamespace(
        clock=clock, host=host, collector=collector, transport=transport, scheduler=scheduler
    )
    identity, source, request, handle = add_source(result, policy=policy, state=state, stop=stop)
    result.identity, result.source, result.request, result.handle = (
        identity,
        source,
        request,
        handle,
    )
    result.key = identity.source_id
    return result


def add_source(c, *, policy=None, state="RUNNING", stop=True, harness_id=None):
    request = HarnessQueueRequest(
        harness_id=harness_id or uuid4(),
        run_id=uuid4(),
        limits=ResourceLimits(cpu_cores=1.0, ram_bytes=512),
    )
    handle = Handle(stop)
    c.host.submit(request, handle)
    if state == "RUNNING":
        c.host.dispatch_next()
    binding = SOCBinding(
        agent_id=uuid4(),
        harness_id=request.harness_id,
        run_id=request.run_id,
        request_id=request.request_id,
        agent_source_sha256="a" * 64,
        soc_revision=REVISION,
        execution_evidence="SIMULATED",
    )
    identity = ReportSourceIdentity(source_id=uuid4(), binding=binding)
    source = Source(identity, c.clock)
    c.scheduler.register(identity, source, policy=policy)
    return identity, source, request, handle


def envelope(c, *, sequence=1, observation=None, identity=None):
    raw = (observation or c.source.observe()).model_dump_json()
    return ReportEnvelope(
        source=identity or c.identity,
        sequence=sequence,
        sent_at=c.clock.now(),
        payload_json=raw,
        payload_sha256=hashlib.sha256(raw.encode()).hexdigest(),
    )


def test_virtual_sixty_second_schedule_and_no_wait_or_implicit_detection():
    c = case()
    assert c.scheduler.snapshot(c.key).next_report_at == START + timedelta(seconds=60)
    c.scheduler.tick()
    c.clock.at(59)
    c.scheduler.tick()
    assert c.source.calls == 0
    c.clock.at(60)
    assert c.scheduler.tick()[0].state == "ACTIVE"
    c.scheduler.tick()
    assert c.source.calls == 1
    view = c.scheduler.snapshot(c.key)
    assert view.requested_at == view.last_attempt_at == view.last_success_at == c.clock.now()
    assert view.next_report_at == START + timedelta(seconds=120)
    c.clock.at(120)
    c.scheduler.tick()
    assert c.source.calls == 2
    assert c.source.detection_period == 7
    assert c.collector.snapshot(c.key).freshness == "FRESH"
    assert c.collector.snapshot(c.key).current_risk == "UNKNOWN"
    assert c.handle.starts == 1 and c.handle.stops == 0


def test_harness_specific_period_and_same_harness_different_runs_are_separate():
    c = case()
    identity, source, _, _ = add_source(
        c, harness_id=c.request.harness_id, policy=ReportCollectionPolicy(interval_seconds=20)
    )
    c.clock.at(20)
    c.scheduler.tick()
    assert source.calls == 1 and c.source.calls == 0
    c.clock.at(60)
    c.scheduler.tick()
    first, second = c.collector.snapshot(c.key), c.collector.snapshot(identity.source_id)
    assert c.source.calls == 1 and source.calls == 2
    assert first.source.binding.run_id != second.source.binding.run_id
    assert first.latest_report_id != second.latest_report_id
    assert len(c.host.resource_snapshot().reservations) == 2


def test_change_period_does_not_change_detection_or_reset_inflight_budget():
    c = case(faults=("DROP_BEFORE",))
    c.clock.at(60)
    c.scheduler.tick()
    before = c.scheduler.snapshot(c.key)
    c.clock.at(62)
    c.scheduler.change_period(c.key, 30)
    after = c.scheduler.snapshot(c.key)
    assert after.pending_envelope_id == before.pending_envelope_id
    assert after.attempts == before.attempts == 1
    assert after.retry_at == before.retry_at == START + timedelta(seconds=65)
    assert after.next_report_at == START + timedelta(seconds=92)
    c.clock.at(65)
    c.scheduler.tick()
    c.clock.at(92)
    c.scheduler.tick()
    assert c.source.calls == 2 and c.source.detection_period == 7
    assert any(e.code == "PERIOD_CHANGED" for e in c.collector.store.audit())


def test_missing_stale_latches_until_a_new_report_and_late_tick_has_no_catchup_burst():
    c = case()
    c.clock.at(66)
    assert c.collector.snapshot(c.key).freshness == "STALE"
    assert c.collector.snapshot(c.key).missed_episodes == 1
    c.scheduler.change_period(c.key, 120)
    assert c.collector.snapshot(c.key).freshness == "STALE"
    c.clock.at(600)
    c.scheduler.tick()
    assert c.source.calls == 1
    assert c.collector.snapshot(c.key).freshness == "FRESH"
    assert c.scheduler.snapshot(c.key).next_report_at == START + timedelta(seconds=720)
    assert sum(e.code == "MISSED" for e in c.collector.store.audit()) == 1


@pytest.mark.parametrize("fault", ["DROP_BEFORE", "DROP_ACK"])
def test_bounded_resend_reuses_envelope_and_lost_ack_is_idempotent(fault):
    c = case(faults=(fault,))
    c.clock.at(60)
    c.scheduler.tick()
    first = c.scheduler.snapshot(c.key)
    assert first.state == "RETRYING" and first.attempts == 1
    c.clock.at(64)
    c.scheduler.tick()
    assert c.scheduler.snapshot(c.key).attempts == 1
    c.clock.at(65)
    c.scheduler.tick()
    after = c.scheduler.snapshot(c.key)
    assert after.state == "ACTIVE" and after.attempts == 2 and after.next_sequence == 2
    assert c.source.calls == 1
    assert after.pending_envelope_id is None
    assert after.last_success_at == START + timedelta(seconds=60 if fault == "DROP_ACK" else 65)
    accepted = [e for e in c.collector.store.audit() if e.code == "ACCEPTED"]
    assert len(accepted) == 1
    assert accepted[0].envelope_id == first.pending_envelope_id
    if fault == "DROP_ACK":
        assert any(e.code == "DELIVERY_DUPLICATE" for e in c.collector.store.audit())
    assert c.host.resource_snapshot().reservations
    assert c.handle.stops == 0


@pytest.mark.parametrize("retries", [0, 1, 3])
def test_retry_exhaustion_keeps_delivery_unknown_and_never_releases_or_auto_retries(retries):
    c = case(faults=("DROP_BEFORE",) * 4, policy=ReportCollectionPolicy(max_retries=retries))
    for n in range(retries + 1):
        c.clock.at(60 + 5 * n)
        c.scheduler.tick()
    state = c.scheduler.snapshot(c.key)
    assert state.state == "DELIVERY_UNKNOWN"
    assert state.attempts == retries + 1
    assert state.next_report_at is None and state.retry_at is None
    assert state.pending_envelope_id is not None
    c.clock.at(1000)
    c.scheduler.tick()
    assert c.scheduler.snapshot(c.key).state == "DELIVERY_UNKNOWN"
    assert c.source.calls == 1 and c.handle.stops == 0
    assert c.collector.snapshot(c.key).freshness == "STALE"
    assert c.host.resource_snapshot().reservations


def test_source_failure_retries_then_new_cycle_without_stopping_agent():
    c = case()
    c.source.failure = SOCObservationUnavailable("private failure must not be stored")
    c.clock.at(60)
    c.scheduler.tick()
    c.clock.at(65)
    c.scheduler.tick()
    assert c.scheduler.snapshot(c.key).state == "FAILED"
    assert c.source.calls == 2
    c.source.failure = None
    c.clock.at(120)
    c.scheduler.tick()
    assert c.scheduler.snapshot(c.key).state == "ACTIVE"
    assert c.scheduler.snapshot(c.key).next_sequence == 2
    assert c.source.calls == 3 and c.handle.stops == 0
    assert "private failure" not in str(c.collector.store.audit())


def test_malformed_source_is_not_retried_as_transient_failure():
    c = case()
    c.source.fixed = {"private": "not an observation"}
    c.clock.at(60)
    c.scheduler.tick()
    state = c.scheduler.snapshot(c.key)
    assert state.state == "FAILED" and state.last_error == "REPORT_INVALID"
    assert state.retry_at is None
    assert len(c.collector.store.reports) == 0


def test_sequence_gap_reversal_conflict_and_exact_duplicate_ack():
    c = case()
    c.clock.at(60)
    first = envelope(c)
    assert c.collector.receive(alter(first, sequence=2)).code == "SEQUENCE_GAP"
    assert c.collector.receive(first).code == "ACCEPTED"
    assert c.collector.receive(first).code == "DELIVERY_DUPLICATE"
    assert c.collector.receive(alter(first, envelope_id=uuid4())).code == "SEQUENCE_CONFLICT"
    assert c.collector.receive(alter(first, sequence=2)).code == "ENVELOPE_ID_REPLAY"
    second = envelope(c, sequence=2)
    assert c.collector.receive(second).status == "ACK"
    assert c.collector.receive(first).code == "DELIVERY_DUPLICATE"
    assert c.collector.snapshot(c.key).latest_report_id != UUID(
        json.loads(first.payload_json)["report"]["report_id"]
    )


def test_repeated_report_does_not_reset_latest_timestamp_or_stale_episode():
    c = case()
    c.clock.at(60)
    fixed = c.source.observe()
    assert c.collector.receive(envelope(c, observation=fixed)).code == "ACCEPTED"
    c.clock.at(120)
    assert (
        c.collector.receive(envelope(c, sequence=2, observation=fixed)).code == "REPORT_DUPLICATE"
    )
    assert c.collector.snapshot(c.key).last_success_at == START + timedelta(seconds=60)
    c.clock.at(126)
    assert c.collector.snapshot(c.key).freshness == "STALE"
    assert (
        c.collector.receive(envelope(c, sequence=3, observation=fixed)).code == "REPORT_DUPLICATE"
    )
    state = c.collector.snapshot(c.key)
    assert state.freshness == "STALE" and state.current_risk == "UNKNOWN"
    assert state.last_success_at == START + timedelta(seconds=60)


def test_envelope_payload_tamper_never_advances_sequence_or_stores_content():
    c = case()
    frame = envelope(c)
    tampered = frame.model_copy(update={"payload_json": frame.payload_json + " "})
    assert c.collector.receive(tampered).code == "PAYLOAD_TAMPERED"
    assert not len(c.collector.store.reports)
    assert c.collector.receive(frame).code == "ACCEPTED"


@pytest.mark.parametrize(
    "field,value",
    [
        ("raw_log", "private-canary"),
        ("provider_context", "private-canary"),
        ("tool_arguments", "private-canary"),
    ],
)
def test_invalid_report_payload_is_nacked_and_audit_contains_only_hash(field, value):
    c = case()
    frame = envelope(c)
    payload = json.loads(frame.payload_json)
    payload["report"][field] = value
    raw = json.dumps(payload)
    bad = alter(frame, payload_json=raw, payload_sha256=hashlib.sha256(raw.encode()).hexdigest())
    receipt = c.collector.receive(bad)
    assert receipt.code == "REPORT_INVALID" and receipt.status == "NACK"
    assert value not in str(c.collector.store.audit())
    assert not len(c.collector.store.reports)
    event = c.collector.store.audit()[-1]
    assert event.payload_sha256 == bad.payload_sha256 and event.report_sha256 is None


def test_evidence_validation_and_policy_guards_are_reused():
    c = case()
    c.source.risk = "high"
    frame = envelope(c)
    data = json.loads(frame.payload_json)
    data["report"]["evidence_references"] = []
    raw = json.dumps(data)
    frame = alter(frame, payload_json=raw, payload_sha256=hashlib.sha256(raw.encode()).hexdigest())
    assert c.collector.receive(frame).code == "REPORT_INVALID"
    data = json.loads(envelope(c).payload_json)
    data["report"]["policy_status"]["restricted_response"] = "READY"
    raw = json.dumps(data)
    frame = alter(frame, payload_json=raw, payload_sha256=hashlib.sha256(raw.encode()).hexdigest())
    assert c.collector.receive(frame).status == "NACK"


def test_source_identity_and_report_binding_cannot_be_swapped():
    c = case()
    frame = envelope(c)
    assert (
        c.collector.receive(alter(frame, source=alter(c.identity, source_id=uuid4()))).code
        == "SOURCE_UNKNOWN"
    )
    changed = alter(c.identity, binding=alter(c.identity.binding, agent_source_sha256="c" * 64))
    assert c.collector.receive(alter(frame, source=changed)).code == "IDENTITY_MISMATCH"
    data = json.loads(frame.payload_json)
    data["report"]["binding"]["agent_source_sha256"] = "d" * 64
    raw = json.dumps(data)
    assert (
        c.collector.receive(
            alter(frame, payload_json=raw, payload_sha256=hashlib.sha256(raw.encode()).hexdigest())
        ).code
        == "IDENTITY_MISMATCH"
    )


@pytest.mark.parametrize("offset", [-301, 1])
def test_old_and_future_report_are_not_latest(offset):
    c = case()
    c.clock.at(400 + offset)
    obs = c.source.observe()
    c.clock.at(400)
    assert c.collector.receive(envelope(c, observation=obs)).code == "STALE"
    assert c.collector.snapshot(c.key).latest_report_id is None


@pytest.mark.parametrize("offset", [-301, 1])
def test_envelope_sent_time_bounds(offset):
    c = case()
    frame = envelope(c)
    changed = alter(frame, sent_at=START + timedelta(seconds=offset))
    assert c.collector.receive(changed).code == "STALE"


def test_report_id_tamper_and_generation_reversal_do_not_replace_latest():
    c = case()
    c.clock.at(60)
    first = envelope(c)
    assert c.collector.receive(first).status == "ACK"
    original = SOCObservation.model_validate_json(first.payload_json)
    altered = alter(original, report=alter(original.report, agent_health="DEGRADED"))
    assert (
        c.collector.receive(envelope(c, sequence=2, observation=altered)).code
        == "REPORT_ID_CONFLICT"
    )
    past = START + timedelta(seconds=59)
    earlier = alter(
        original,
        report=alter(
            original.report,
            report_id=uuid4(),
            generated_at=past,
            reporting_period_start=past,
            reporting_period_end=past,
        ),
    )
    assert (
        c.collector.receive(envelope(c, sequence=2, observation=earlier)).code
        == "REPORT_OUT_OF_ORDER"
    )
    assert c.collector.snapshot(c.key).latest_report_id == original.report.report_id


@pytest.mark.parametrize(
    "lifecycle,health", [("FAILED", "FAILED"), ("EXITED", "STOPPED"), ("STOPPING", "UNKNOWN")]
)
def test_soc_terminal_status_stops_collection_but_not_host_or_reservation(lifecycle, health):
    c = case()
    c.clock.at(60)
    c.scheduler.tick()
    c.source.lifecycle = lifecycle
    c.clock.at(120)
    c.scheduler.tick()
    c.clock.at(121)
    c.scheduler.tick()
    view = c.collector.snapshot(c.key)
    assert view.soc_state == lifecycle and view.execution_state == "UNKNOWN"
    assert view.current_health == health
    assert c.scheduler.snapshot(c.key).state == "STOPPED"
    c.clock.at(240)
    c.scheduler.tick()
    assert c.source.calls == 2
    assert c.handle.stops == 0 and c.host.resource_snapshot().reservations


@pytest.mark.parametrize("action", ["cancel", "fail", "finish", "unknown"])
def test_host_terminal_and_unknown_states_never_trigger_soc_query_or_return_resources(action):
    c = case(stop=action != "unknown")
    if action in ("cancel", "unknown"):
        c.host.cancel(c.request.request_id)
    else:
        c.host.finish(c.request.run_id, exit_code=1 if action == "fail" else 0)
    c.clock.at(60)
    c.scheduler.tick()
    assert c.source.calls == 0
    assert c.scheduler.snapshot(c.key).state == (
        "HOST_UNKNOWN" if action == "unknown" else "STOPPED"
    )
    assert bool(c.host.resource_snapshot().reservations) == (action == "unknown")
    if action == "unknown":
        assert c.collector.snapshot(c.key).host_state == "UNKNOWN"
        assert c.collector.snapshot(c.key).execution_state == "UNKNOWN"


def test_queued_harness_is_not_missing_until_host_starts():
    c = case(state="QUEUED")
    c.clock.at(200)
    c.scheduler.tick()
    assert c.source.calls == 0
    assert c.collector.snapshot(c.key).freshness == "UNKNOWN"
    c.host.dispatch_next()
    c.scheduler.tick()
    assert c.source.calls == 1
    assert c.collector.snapshot(c.key).missed_episodes == 0


def test_cancellation_inside_source_read_is_rejected_centrally():
    c = case()
    original = c.source.observe

    def cancelling():
        c.host.cancel(c.request.request_id)
        return original()

    c.source.observe = cancelling
    c.clock.at(60)
    c.scheduler.tick()
    assert c.scheduler.snapshot(c.key).last_error == "HOST_NOT_RUNNING"
    assert c.collector.snapshot(c.key).latest_report_id is None


def test_risk_and_health_counts_are_advisory_and_audit_preserves_changes():
    c = case()
    c.source.risk = "low"
    c.clock.at(60)
    c.scheduler.tick()
    c.source.risk = "high"
    c.clock.at(120)
    c.scheduler.tick()
    tally = c.collector.aggregate()
    assert tally["risk_counts"]["high"] == tally["health_counts"]["HEALTHY"] == 1
    assert "overall_risk" not in tally
    event = [e for e in c.collector.store.audit() if e.code == "ACCEPTED"][-1]
    assert event.risk_before == "low" and event.risk_after == "high"
    assert event.report_sha256 is not None
    assert event.audit_integrity == "NOT_VERIFIED"
    c.clock.at(186)
    assert c.collector.aggregate()["risk_counts"]["UNKNOWN"] == 1
    assert c.collector.aggregate()["freshness_counts"]["STALE"] == 1
    assert c.host.resource_snapshot().reservations


def test_duplicate_receive_race_has_one_publication_and_original_success_time():
    c = case()
    frame = envelope(c)
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(c.collector.receive, (frame,) * 8))
    assert sum(r.code == "ACCEPTED" for r in receipts) == 1
    assert sum(r.code == "DELIVERY_DUPLICATE" for r in receipts) == 7
    assert len(c.collector.store.reports) == 1
    assert c.collector.snapshot(c.key).last_success_at == START


def test_audit_publication_failure_rolls_back_report_and_does_not_ack():
    class FailingStore(MemorySecurityReportStore):
        fail = True

        def append(self, **kwargs):
            result = super().append(**kwargs)
            if kwargs["code"] == "ACCEPTED" and self.fail:
                self.fail = False
                raise RuntimeError("private store failure")
            return result

    store = FailingStore()
    c = case(store=store)
    frame = envelope(c)
    assert c.collector.receive(frame).code == "UNAVAILABLE"
    assert not len(store.reports) and store.latest(c.key) is None
    assert not any(e.code == "ACCEPTED" for e in store.audit())
    assert "private store failure" not in str(store.audit())
    assert c.collector.receive(frame).code == "ACCEPTED"
    assert c.handle.stops == 0


def test_full_audit_rejects_without_report_acceptance_or_silent_eviction():
    c = case(store=MemorySecurityReportStore(max_audit_events=1))
    frame = envelope(c)
    assert c.collector.receive(frame).code == "CAPACITY"
    assert len(c.collector.store.audit()) == 1
    assert not len(c.collector.store.reports)
    assert c.host.resource_snapshot().reservations


@pytest.mark.parametrize("capacity", ["reports", "deliveries"])
def test_bounded_report_and_delivery_storage_preserves_existing_records(capacity):
    c = case(
        store=MemorySecurityReportStore(max_reports=1) if capacity == "reports" else None,
        max_deliveries=1 if capacity == "deliveries" else 1024,
    )
    first = envelope(c)
    assert c.collector.receive(first).code == "ACCEPTED"
    assert c.collector.receive(envelope(c, sequence=2)).code == "CAPACITY"
    assert c.collector.receive(first).code == "DELIVERY_DUPLICATE"
    assert len(c.collector.store.reports) == 1


def test_registration_is_bounded_and_duplicate_source_or_binding_is_not_replaced():
    c = case(max_sources=2)
    with pytest.raises(ValueError, match="DUPLICATE"):
        c.scheduler.register(c.identity, c.source)
    with pytest.raises(ValueError, match="DUPLICATE"):
        c.scheduler.register(alter(c.identity, source_id=uuid4()), c.source)
    assert c.source.calls == 0
    small = case(max_sources=1)
    with pytest.raises(ValueError, match="CAPACITY"):
        small.scheduler.register(alter(small.identity, source_id=uuid4()), small.source)


@pytest.mark.parametrize(
    "changes",
    [
        {"interval_seconds": 0},
        {"interval_seconds": True},
        {"max_retries": 4},
        {"retry_seconds": 0},
        {"grace_seconds": -1},
    ],
)
def test_invalid_policy_rejected(changes):
    with pytest.raises(ValidationError):
        ReportCollectionPolicy(**changes)


def test_mock_transport_cannot_claim_authenticated_or_measured_source():
    c = case()
    with pytest.raises(ValidationError):
        alter(c.identity, authenticated_network=True)
    with pytest.raises(ValidationError):
        alter(c.identity, binding=alter(c.identity.binding, execution_evidence="MEASURED"))


def test_ack_nack_contract_and_json_roundtrip():
    c = case()
    frame = envelope(c)
    receipt = c.collector.receive(frame)
    assert ReportDeliveryReceipt.model_validate_json(receipt.model_dump_json()) == receipt
    assert ReportEnvelope.model_validate_json(frame.model_dump_json()) == frame
    for changes in (
        {"code": "TIMEOUT"},
        {"status": "NACK"},
        {"report_id": None},
        {"report_received_at": START + timedelta(seconds=1)},
    ):
        with pytest.raises(ValidationError):
            alter(receipt, **changes)
    snapshot = c.collector.snapshot(c.key)
    assert type(snapshot).model_validate_json(snapshot.model_dump_json()) == snapshot
    for field in ("host_state", "execution_state"):
        with pytest.raises(ValidationError) as caught:
            alter(snapshot, **{field: "private-canary-value"})
        assert "private-canary-value" not in str(caught.value)


def test_forged_ack_never_advances_sender_or_records_success():
    c = case(policy=ReportCollectionPolicy(max_retries=0))

    class Forged:
        def send(self, frame):
            return ReportDeliveryReceipt(
                envelope_id=frame.envelope_id,
                source_id=frame.source.source_id,
                sequence=frame.sequence,
                payload_sha256=frame.payload_sha256,
                status="ACK",
                code="ACCEPTED",
                report_id=uuid4(),
                received_at=c.clock.now(),
                report_received_at=c.clock.now(),
            )

    c.scheduler.transport = Forged()
    c.clock.at(60)
    c.scheduler.tick()
    view = c.scheduler.snapshot(c.key)
    assert view.state == "DELIVERY_UNKNOWN" and view.last_error == "TRANSPORT_FAILURE"
    assert view.last_success_at is None and view.next_sequence == 1
    assert c.collector.snapshot(c.key).latest_report_id is None


def test_clock_reversal_and_naive_clock_fail_without_report_request():
    c = case()
    c.clock.at(5)
    c.scheduler.tick()
    c.clock.at(4)
    with pytest.raises(ValueError, match="CLOCK_REVERSED"):
        c.scheduler.tick()
    c.clock.value = START.replace(tzinfo=None)
    with pytest.raises(ValueError, match="AWARE_COLLECTION_CLOCK"):
        c.scheduler.tick()
    assert c.source.calls == 0


def test_unknown_risk_freshness_and_unknown_host_are_independent():
    c = case(stop=False)
    c.clock.at(60)
    c.scheduler.tick()
    state = c.collector.snapshot(c.key)
    assert state.current_risk == "UNKNOWN" and state.freshness == "FRESH"
    c.clock.at(126)
    assert c.collector.snapshot(c.key).freshness == "STALE"
    c.host.cancel(c.request.request_id)
    state = c.collector.snapshot(c.key)
    assert state.host_state == state.execution_state == "UNKNOWN"
    assert state.freshness == "STALE" and state.current_health == "UNKNOWN"
    assert c.host.resource_snapshot().reservations


def test_fixed_mock_does_not_generate_fake_reports_or_refresh_duplicate_liveness():
    c = case()
    c.source.fixed = c.source.observe()
    for seconds in (60, 120, 180):
        c.clock.at(seconds)
        c.scheduler.tick()
    state = c.collector.snapshot(c.key)
    assert state.freshness == "STALE"
    assert state.last_success_at == START + timedelta(seconds=60)
    assert len(c.collector.store.reports) == 1
    assert c.scheduler.snapshot(c.key).last_success_at == state.last_success_at
    assert sum(e.code == "ACCEPTED" for e in c.collector.store.audit()) == 1


def test_full_audit_pauses_requests_without_querying_or_stopping_soc():
    c = case(store=MemorySecurityReportStore(max_audit_events=1))
    c.clock.at(60)
    c.scheduler.tick()
    state = c.scheduler.snapshot(c.key)
    assert state.last_error == "CAPACITY" and state.next_report_at is None
    assert state.state == "FAILED" and c.source.calls == 0
    c.clock.at(120)
    c.scheduler.tick()
    assert c.source.calls == c.handle.stops == 0
    assert c.host.resource_snapshot().reservations


def test_transport_exception_is_sanitized_and_bounded():
    c = case()

    class FailingTransport:
        def send(self, frame):
            raise RuntimeError("private transport canary must not be stored")

    c.scheduler.transport = FailingTransport()
    c.clock.at(60)
    c.scheduler.tick()
    c.clock.at(65)
    c.scheduler.tick()
    assert c.scheduler.snapshot(c.key).state == "DELIVERY_UNKNOWN"
    events = c.collector.store.audit()
    assert "private transport canary" not in str(events)
    assert any(e.code == "TRANSPORT_FAILURE" and e.stage == "SCHEDULER" for e in events)
    assert c.source.calls == 1 and c.handle.stops == 0


def test_audit_json_sequence_state_changes_and_integrity_is_not_verified():
    c = case()
    c.clock.at(60)
    c.scheduler.tick()
    c.collector.snapshot(c.key)
    c.host.finish(c.request.run_id, exit_code=0)
    c.collector.snapshot(c.key)
    events = c.collector.store.audit()
    assert [e.sequence for e in events] == list(range(1, len(events) + 1))
    assert any(e.code == "SOC_CHANGED" and e.soc_after == "RUNNING" for e in events)
    assert any(e.code == "HOST_CHANGED" and e.host_after == "COMPLETED" for e in events)
    accepted = next(e for e in events if e.code == "ACCEPTED")
    assert accepted.report_sha256 == c.collector.store.latest(c.key)[0].digest
    assert all(type(e).model_validate_json(e.model_dump_json()) == e for e in events)
    with pytest.raises(ValidationError):
        alter(accepted, audit_integrity="VERIFIED")


def test_one_unavailable_source_does_not_stop_other_harness_reporting():
    c = case()
    identity, source, _, handle = add_source(c)
    c.source.failure = SOCObservationUnavailable("unavailable")
    c.clock.at(60)
    c.scheduler.tick()
    assert c.scheduler.snapshot(c.key).state == "RETRYING"
    assert c.scheduler.snapshot(identity.source_id).state == "ACTIVE"
    assert source.calls == 1 and handle.stops == c.handle.stops == 0
    assert len(c.host.resource_snapshot().reservations) == 2


def test_concurrent_ticks_do_not_issue_duplicate_periodic_requests():
    c = case()
    c.clock.at(60)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: c.scheduler.tick(), range(8)))
    assert c.source.calls == 1
    assert sum(e.code == "REQUESTED" for e in c.collector.store.audit()) == 1
    assert c.scheduler.snapshot(c.key).next_sequence == 2


def test_period_change_does_not_resume_uncertain_delivery_or_reissue_report():
    c = case(faults=("DROP_ACK", "DROP_ACK"))
    c.clock.at(60)
    c.scheduler.tick()
    c.clock.at(65)
    c.scheduler.tick()
    assert c.scheduler.snapshot(c.key).state == "DELIVERY_UNKNOWN"
    assert c.collector.snapshot(c.key).freshness == "FRESH"
    c.scheduler.change_period(c.key, 10)
    c.clock.at(100)
    c.scheduler.tick()
    assert c.scheduler.snapshot(c.key).state == "DELIVERY_UNKNOWN"
    assert c.scheduler.snapshot(c.key).next_report_at is None
    assert c.source.calls == 1
    assert len(c.collector.store.reports) == 1
    assert c.handle.stops == 0


def test_invalid_period_change_is_atomic_and_oversized_envelope_is_nacked():
    c = case()
    before = c.scheduler.snapshot(c.key)
    with pytest.raises(ValidationError):
        c.scheduler.change_period(c.key, 0)
    assert c.scheduler.snapshot(c.key).next_report_at == before.next_report_at
    assert not any(e.code == "PERIOD_CHANGED" for e in c.collector.store.audit())
    for invalid in ("x" * 70000, "\ud800"):
        frame = envelope(c).model_copy(update={"payload_json": invalid})
        assert c.collector.receive(frame).code == "INVALID_ENVELOPE"
    assert not len(c.collector.store.reports)


@pytest.mark.parametrize("fault", ["DROP_BEFORE", "SOURCE_UNAVAILABLE"])
def test_retry_longer_than_period_does_not_start_another_cycle_at_same_clock_time(fault):
    c = case(
        policy=ReportCollectionPolicy(interval_seconds=1, retry_seconds=5),
        faults=("DROP_BEFORE",) if fault == "DROP_BEFORE" else (),
    )
    if fault == "SOURCE_UNAVAILABLE":
        c.source.failure = SOCObservationUnavailable("fixture")
    c.clock.at(1)
    c.scheduler.tick()
    c.clock.at(6)
    c.scheduler.tick()
    before = c.source.calls
    c.scheduler.tick()
    assert c.source.calls == before
    assert c.scheduler.snapshot(c.key).next_report_at == START + timedelta(seconds=7)


@pytest.mark.parametrize("pending", [False, True])
def test_confirmed_host_exit_clears_schedule_but_keeps_unacknowledged_delivery_unknown(pending):
    c = case(faults=("DROP_ACK",) if pending else ())
    c.clock.at(60)
    c.scheduler.tick()
    c.host.finish(c.request.run_id, exit_code=0)
    c.clock.at(61)
    c.scheduler.tick()
    view = c.scheduler.snapshot(c.key)
    assert view.state == ("DELIVERY_UNKNOWN" if pending else "STOPPED")
    assert view.next_report_at is None and view.retry_at is None
    assert (view.pending_envelope_id is not None) == pending
    assert c.source.calls == 1 and c.handle.stops == 0
    assert c.collector.snapshot(c.key).host_state == "COMPLETED"


def test_unavailable_audit_is_not_falsely_diagnosed_as_capacity_or_acknowledged():
    class UnavailableStore(MemorySecurityReportStore):
        unavailable = False

        def append(self, **kwargs):
            if self.unavailable:
                raise RuntimeError("private memory-store failure")
            return super().append(**kwargs)

    store = UnavailableStore()
    c = case(store=store)
    store.unavailable = True
    frame = envelope(c)
    receipt = c.collector.receive(frame)
    assert receipt.code == "AUDIT_UNAVAILABLE" and receipt.status == "NACK"
    assert not len(store.reports)
    before = c.source.calls
    c.clock.at(60)
    c.scheduler.tick()
    state = c.scheduler.snapshot(c.key)
    assert state.last_error == "AUDIT_UNAVAILABLE" and state.next_report_at is None
    assert c.source.calls == before and c.handle.stops == 0


@pytest.mark.parametrize("fault", ["DROP_BEFORE", "DROP_ACK"])
@pytest.mark.parametrize("failure", ["unavailable", "capacity"])
def test_retry_audit_failure_keeps_uncertain_delivery(fault, failure, monkeypatch):
    c = case(faults=(fault,))
    c.clock.at(60)
    c.scheduler.tick()
    before = c.scheduler.snapshot(c.key)
    pending = c.scheduler._entries[c.key].pending
    reservations = c.host.resource_snapshot().reservations
    append = c.collector.store.append

    def fail_request(**kwargs):
        if kwargs["code"] == "REQUESTED":
            if failure == "capacity":
                raise ValueError("REPORT_AUDIT_CAPACITY")
            raise RuntimeError("private audit failure")
        return append(**kwargs)

    monkeypatch.setattr(c.collector.store, "append", fail_request)
    c.clock.at(65)
    c.scheduler.tick()
    after = c.scheduler.snapshot(c.key)
    assert after.state == "DELIVERY_UNKNOWN"
    assert after.pending_envelope_id == before.pending_envelope_id
    assert c.scheduler._entries[c.key].pending.digest == pending.digest
    assert after.next_sequence == before.next_sequence == 1
    assert after.next_report_at is None and after.retry_at is None
    assert after.last_success_at is None
    assert after.last_error == ("CAPACITY" if failure == "capacity" else "AUDIT_UNAVAILABLE")
    assert len(c.collector.store.reports) == (1 if fault == "DROP_ACK" else 0)
    c.clock.at(1000)
    c.scheduler.tick()
    assert c.scheduler.snapshot(c.key).pending_envelope_id == before.pending_envelope_id
    assert c.source.calls == 1 and c.handle.stops == 0
    assert c.host.resource_snapshot().reservations == reservations
