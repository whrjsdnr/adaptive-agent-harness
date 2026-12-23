"""Offline report contracts and Mock reception preserve Host/SOC authority boundaries."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from threading import Event, Thread
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts import EvidenceKind, ResourceLimits, known
from adaptive_agent_harness.contracts.scheduling import (
    HarnessQueueRequest,
    HostResourceAvailability,
)
from adaptive_agent_harness.contracts.security_report import (
    MAX_REPORT_BYTES,
    AssessmentSummary,
    DetectedSecurityEvent,
    ReadOnlyInvestigationResult,
    ReportEvidenceReference,
    ReportPolicyStatus,
    SecurityReport,
    SecurityRisk,
    SOCBinding,
    SOCModelResultReference,
    SOCObservation,
)
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.orchestration.security_reports import (
    SecurityReportReceiver,
    SOCRuntimeAdapter,
)
from adaptive_agent_harness.porting.soc_runtime import MockSOCAdapter

NOW = datetime(2026, 10, 16, 0, 0, tzinfo=UTC)
REVISION = "e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b"


def alter(model, **changes):
    return type(model).model_validate({**model.model_dump(), **changes})


class Handle:
    def __init__(self, *, stop=True, start_failure=False):
        self.stops = 0
        self.stop_result, self.start_failure = stop, start_failure

    def start(self):
        if self.start_failure:
            raise RuntimeError("private failure")

    def stop(self):
        self.stops += 1
        return self.stop_result


def setup(*, state="RUNNING", stop=True, start_failure=False):
    host = HostHarnessManager(
        ResourceLimits(cpu_cores=1.0, ram_bytes=512),
        availability=HostResourceAvailability(
            cpu_cores=known(1.0, "mock pool", EvidenceKind.SIMULATED),
            ram_bytes=known(512, "mock pool", EvidenceKind.SIMULATED),
        ),
    )
    request = HarnessQueueRequest(
        harness_id=uuid4(), run_id=uuid4(), limits=ResourceLimits(cpu_cores=1.0, ram_bytes=512)
    )
    handle = Handle(stop=stop, start_failure=start_failure)
    host.submit(request, handle)
    if state != "QUEUED":
        host.reserve_next()
    if state not in ("QUEUED", "RESERVED"):
        host.start_reserved(request.request_id)
    binding = SOCBinding(
        agent_id=uuid4(),
        harness_id=request.harness_id,
        run_id=request.run_id,
        request_id=request.request_id,
        agent_source_sha256="a" * 64,
        soc_revision=REVISION,
        execution_evidence=EvidenceKind.SIMULATED,
    )
    report = SecurityReport(
        report_id=uuid4(),
        agent_id=binding.agent_id,
        harness_id=binding.harness_id,
        binding=binding,
        generated_at=NOW,
        reporting_period_start=NOW - timedelta(seconds=60),
        reporting_period_end=NOW,
        execution_evidence=EvidenceKind.SIMULATED,
    )
    return host, request, handle, report


def reference(report, kind, *, record_id=None, digest="b" * 64):
    return ReportEvidenceReference(
        reference_id=uuid4(),
        agent_id=report.agent_id,
        run_id=report.binding.run_id,
        source_record_id=record_id or uuid4(),
        source_sha256=digest,
        kind=kind,
        evidence=report.execution_evidence,
    )


def observation(report, state="RUNNING"):
    return SOCObservation(report=report, runtime_state=state)


def adapter(host, report, *, state="RUNNING", **kwargs):
    return SOCRuntimeAdapter(
        host, report.binding, MockSOCAdapter(observation(report, state)), **kwargs
    )


def supported_report(report, risk="high"):
    assessment_id = uuid4()
    refs = [
        reference(report, k, record_id=assessment_id if k == "ASSESSMENT" else None)
        for k in ("ASSESSMENT", "EVENT", "READ_ONLY_TOOL", "POLICY", "AUDIT")
    ]
    return alter(
        report,
        overall_risk=risk,
        agent_health="HEALTHY",
        evidence_references=tuple(refs),
        assessment_summary=AssessmentSummary(
            status="REPORTED",
            assessment_id=assessment_id,
            risk=risk,
            evidence_references=(refs[0].reference_id,),
        ),
        detected_events=(
            DetectedSecurityEvent(
                event_id=uuid4(),
                incident_id=uuid4(),
                category="AUTHENTICATION",
                severity=risk,
                evidence_references=(refs[1].reference_id,),
            ),
        ),
        investigations=(
            ReadOnlyInvestigationResult(
                incident_id=uuid4(),
                result_id=uuid4(),
                permission="system_read",
                status="REPORTED",
                evidence_references=(refs[2].reference_id,),
            ),
        ),
        policy_status=ReportPolicyStatus(
            decision="deny",
            write_status="WRITE_DENIED",
            evidence_references=(refs[3].reference_id,),
            audit_references=(refs[4].reference_id,),
        ),
    )


def test_unknown_is_not_healthy_or_low_risk_and_models_are_not_invented():
    host, req, _, report = setup()
    view = adapter(host, report)
    assert view.status(now=NOW).execution_state == "UNKNOWN"
    assert view.health_check(now=NOW) == "UNKNOWN"
    before = host.resource_snapshot()
    result = view.poll(now=NOW)
    assert result.receipt == "ACCEPTED"
    stored = view.receiver.get(report.report_id, expected=report.binding)
    assert stored.overall_risk == stored.policy_status.decision == "UNKNOWN"
    assert [m.status for m in stored.model_results] == ["UNKNOWN"] * 3
    assert stored.execution_evidence == "SIMULATED"
    assert not stored.execution_authorized
    assert stored.policy_status.restricted_response == "UNKNOWN"
    assert host.resource_snapshot().reservations == before.reservations
    assert host.status(req.request_id).state == "RUNNING"


@pytest.mark.parametrize("risk", ["info", "low", "medium", "high", "critical", "UNKNOWN"])
def test_reported_risk_read_only_policy_and_audit_are_relayed_not_reclassified(risk):
    host, _, handle, report = setup()
    report = supported_report(report, risk)
    view = adapter(host, report)
    assert view.poll(now=NOW).receipt == "ACCEPTED"
    stored = view.receiver.get(report.report_id, expected=report.binding)
    assert stored.overall_risk == risk
    assert stored.policy_status.decision == "deny"
    assert stored.policy_status.audit_integrity == "NOT_VERIFIED"
    assert stored.investigations[0].permission == "system_read"
    assert view.health_check(now=NOW) == "HEALTHY"
    assert view.health_check(now=NOW + timedelta(seconds=301)) == "UNKNOWN"
    assert handle.stops == 0


def test_json_roundtrip_digest_includes_business_and_metadata_timestamps():
    _, _, _, report = setup()
    report = supported_report(report)
    assert SecurityReport.model_validate_json(report.model_dump_json()) == report
    assert (
        alter(report, created_at=report.created_at + timedelta(seconds=1)).digest != report.digest
    )
    assert alter(report, generated_at=NOW + timedelta(seconds=1)).digest != report.digest
    shifted = NOW.astimezone(timezone(timedelta(hours=9)))
    assert alter(report, generated_at=shifted).generated_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "changes",
    [
        {"reporting_period_start": NOW + timedelta(seconds=1)},
        {"reporting_period_end": NOW + timedelta(seconds=1)},
        {"generated_at": NOW - timedelta(seconds=1)},
        {"generated_at": NOW.replace(tzinfo=None)},
        {"report_version": "security-report:v2"},
        {"schema_version": "2.0"},
        {"agent_id": uuid4()},
        {"harness_id": uuid4()},
        {"execution_evidence": "MEASURED"},
        {"overall_risk": "high"},
        {"execution_authorized": True},
        {"advisory_only": False},
    ],
)
def test_report_contract_fail_closed(changes):
    _, _, _, report = setup()
    with pytest.raises(ValidationError):
        alter(report, **changes)


@pytest.mark.parametrize(
    "field", ["api_key", "raw_log", "tool_arguments", "provider_context", "summary"]
)
def test_raw_sensitive_fields_are_rejected_without_value_in_error(field):
    _, _, _, report = setup()
    private = "private-canary-value-never-log"
    with pytest.raises(ValidationError) as caught:
        alter(report, **{field: private})
    assert private not in str(caught.value)
    assert private not in report.model_dump_json()


def test_schema_blocks_write_authority_and_unknown_restricted_upgrade():
    for changes in (
        {"restricted_response": "READY"},
        {"scope": "WRITE"},
        {"write_status": "ALLOWED"},
        {"audit_integrity": "VERIFIED"},
        {"decision": "allow"},
    ):
        with pytest.raises(ValidationError):
            ReportPolicyStatus(**changes)
    with pytest.raises(ValidationError):
        ReadOnlyInvestigationResult(incident_id=uuid4(), result_id=uuid4(), permission="file_write")


def test_missing_and_cross_run_evidence_are_rejected():
    _, _, _, report = setup()
    full = supported_report(report)
    with pytest.raises(ValidationError, match="EVIDENCE_MISSING"):
        alter(full, evidence_references=())
    for field, value in (("run_id", uuid4()), ("agent_id", uuid4()), ("evidence", "MEASURED")):
        refs = list(full.evidence_references)
        refs[0] = alter(refs[0], **{field: value})
        with pytest.raises(ValidationError, match="PROVENANCE"):
            alter(full, evidence_references=tuple(refs))
    refs = (*full.evidence_references, full.evidence_references[0])
    with pytest.raises(ValidationError, match="DUPLICATE_EVIDENCE"):
        alter(full, evidence_references=refs)
    with pytest.raises(ValidationError, match="WRONG_KIND"):
        alter(
            full,
            assessment_summary=alter(
                full.assessment_summary,
                evidence_references=(full.evidence_references[1].reference_id,),
            ),
        )


@pytest.mark.parametrize("family", ["QUALITY", "EDGE", "DNS"])
def test_model_output_is_hash_reference_to_confirmed_soc_envelope(family):
    host, _, _, report = setup()
    result_id = uuid4()
    ref = reference(report, "MODEL_RESULT", record_id=result_id)
    result = SOCModelResultReference(
        family=family,
        status="REPORTED",
        output_contract="SecurityAIResult",
        result_id=result_id,
        incident_id=uuid4(),
        payload_sha256=ref.source_sha256,
        evidence_references=(ref.reference_id,),
    )
    full = alter(
        report,
        evidence_references=(ref,),
        model_results=tuple(result if m.family == family else m for m in report.model_results),
    )
    assert adapter(host, full).poll(now=NOW).receipt == "ACCEPTED"
    assert "prediction" not in full.model_dump_json()
    with pytest.raises(ValidationError, match="SOURCE_RECORD"):
        alter(full, evidence_references=(alter(ref, source_sha256="c" * 64),))


def test_unobserved_models_missing_slots_and_fabricated_assessment_are_blocked():
    _, _, _, report = setup()
    with pytest.raises(ValidationError):
        SOCModelResultReference(family="QUALITY", status="UNKNOWN", payload_sha256="a" * 64)
    with pytest.raises(ValidationError):
        alter(report, model_results=report.model_results[:2])
    with pytest.raises(ValidationError):
        alter(report, model_results=(report.model_results[0],) * 3)
    with pytest.raises(ValidationError):
        AssessmentSummary(risk="low")


def test_mock_cannot_claim_actual_execution():
    _, _, _, report = setup()
    actual = alter(
        report,
        binding=alter(report.binding, execution_evidence="MEASURED"),
        execution_evidence="MEASURED",
    )
    with pytest.raises(ValueError, match="SIMULATED"):
        MockSOCAdapter(observation(actual))


def test_receiver_duplicate_conflict_capacity_and_cross_binding_access():
    _, _, _, report = setup()
    receiver = SecurityReportReceiver(max_reports=1)
    raw = report.model_dump_json().encode()
    assert receiver.receive(raw, expected=report.binding) == "ACCEPTED"
    assert receiver.receive(raw, expected=report.binding) == "DUPLICATE"
    modified = alter(report, agent_health="DEGRADED")
    with pytest.raises(ValueError, match="ID_CONFLICT"):
        receiver.receive(modified.model_dump_json().encode(), expected=report.binding)
    with pytest.raises(ValueError, match="ARCHIVAL"):
        receiver.receive(
            alter(report, report_id=uuid4()).model_dump_json().encode(), expected=report.binding
        )
    other = alter(report.binding, run_id=uuid4())
    with pytest.raises(ValueError, match="IDENTITY"):
        receiver.receive(raw, expected=other)
    with pytest.raises(ValueError, match="IDENTITY"):
        receiver.get(report.report_id, expected=other)
    assert len(receiver) == 1


def test_receiver_serializes_duplicate_id_race():
    _, _, _, report = setup()
    receiver = SecurityReportReceiver()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(
                lambda _: receiver.receive(
                    report.model_dump_json().encode(), expected=report.binding
                ),
                range(12),
            )
        )
    assert results.count("ACCEPTED") == 1
    assert results.count("DUPLICATE") == 11


def test_size_limit_before_json_parsing_and_aggregate_contract_limit():
    _, _, _, report = setup()
    receiver = SecurityReportReceiver()
    with pytest.raises(ValueError, match="SIZE_LIMIT"):
        receiver.receive(b" " * (MAX_REPORT_BYTES + 1), expected=report.binding)
    # Each reference is legal but their total envelope exceeds the byte cap.
    refs = (reference(report, "EVENT"), *(reference(report, "AUDIT") for _ in range(127)))
    events = tuple(
        DetectedSecurityEvent(
            event_id=uuid4(), incident_id=uuid4(), evidence_references=(refs[0].reference_id,)
        )
        for _ in range(64)
    )
    with pytest.raises(ValidationError, match="SIZE_LIMIT"):
        alter(report, evidence_references=refs, detected_events=events)


@pytest.mark.parametrize("state", ["QUEUED", "RESERVED", "COMPLETED", "FAILED", "CANCELLED"])
def test_non_running_host_never_queries_source(state):
    host, req, _, report = setup(state=state if state in ("QUEUED", "RESERVED") else "RUNNING")
    if state in ("COMPLETED", "FAILED"):
        host.finish(req.run_id, exit_code=0 if state == "COMPLETED" else 1)
    if state == "CANCELLED":
        host.cancel(req.request_id)

    class NeverCalled:
        def observe(self):
            raise AssertionError("must not query cancelled/ended source")

    view = SOCRuntimeAdapter(host, report.binding, NeverCalled())
    assert view.poll(now=NOW).host_state == state
    assert view.health_check(now=NOW) == "UNKNOWN"
    assert len(view.receiver) == 0


@pytest.mark.parametrize("state", ["STOPPING", "EXITED", "FAILED", "UNKNOWN"])
def test_agent_terminal_or_unknown_status_does_not_finalize_host_or_release(state):
    host, req, handle, report = setup()
    before = host.resource_snapshot().reservations
    view = adapter(host, report, state=state)
    result = view.poll(now=NOW)
    assert result.error_code is not None
    assert result.execution_state == "UNKNOWN"
    assert len(view.receiver) == 0
    assert host.resource_snapshot().reservations == before
    assert host.status(req.request_id).state == "RUNNING"
    assert handle.stops == 0
    if state != "UNKNOWN":
        assert view.status(now=NOW).soc_state == state
        assert view.status(now=NOW).execution_state == "UNKNOWN"
        assert view.poll(now=NOW).error_code == "HOST_OR_SOC_NOT_REPORTABLE"


def test_stop_unconfirmed_and_failed_start_remain_unknown_with_reservation():
    for start_failure in (False, True):
        host, req, _, report = setup(stop=False, start_failure=start_failure)
        if not start_failure:
            host.cancel(req.request_id)
        view = adapter(host, report)
        assert view.status(now=NOW).host_state == "UNKNOWN"
        assert view.poll(now=NOW).error_code == "HOST_OR_SOC_NOT_REPORTABLE"
        assert host.resource_snapshot().reservations


def test_cancellation_during_source_call_blocks_report_admission():
    host, req, _, report = setup()

    class CancelDuringRead:
        def observe(self):
            host.cancel(req.request_id)
            return observation(report)

    view = SOCRuntimeAdapter(host, report.binding, CancelDuringRead())
    assert view.poll(now=NOW).error_code == "HOST_CHANGED_DURING_REPORT"
    assert len(view.receiver) == 0


def test_stop_in_progress_is_observable_without_private_state_access():
    host, req, handle, report = setup()
    entered, release = Event(), Event()

    def stop():
        entered.set()
        assert release.wait(3)
        return True

    handle.stop = stop
    thread = Thread(target=lambda: host.stop(req.run_id))
    thread.start()
    try:
        assert entered.wait(3)
        view = adapter(host, report)
        assert view.status(now=NOW).host_state == "STOPPING"
        assert view.poll(now=NOW).error_code == "HOST_OR_SOC_NOT_REPORTABLE"
        assert host.resource_snapshot().reservations
    finally:
        release.set()
        thread.join(3)
    assert not thread.is_alive()


def test_report_failure_is_explicit_and_does_not_release_resources():
    host, _, _, report = setup()
    view = SOCRuntimeAdapter(host, report.binding, MockSOCAdapter())
    assert view.poll(now=NOW).error_code == "SOC_REPORT_UNAVAILABLE"
    assert len(view.receiver) == 0
    assert host.resource_snapshot().reservations


@pytest.mark.parametrize(
    "change", [{"run_id": uuid4()}, {"harness_id": uuid4()}, {"request_id": uuid4()}]
)
def test_adapter_requires_exact_registered_host_binding(change):
    host, _, _, report = setup()
    with pytest.raises((ValueError, KeyError)):
        SOCRuntimeAdapter(
            host, alter(report.binding, **change), MockSOCAdapter(observation(report))
        )


def test_provider_cannot_swap_binding_and_model_copy_cannot_skip_validation():
    host, _, _, report = setup()
    other = alter(report, binding=alter(report.binding, agent_source_sha256="d" * 64))
    view = SOCRuntimeAdapter(host, report.binding, MockSOCAdapter(observation(other)))
    with pytest.raises(ValueError, match="IDENTITY"):
        view.poll(now=NOW)

    class Unsafe:
        def observe(self):
            return observation(report).model_copy(
                update={"report": report.model_copy(update={"overall_risk": SecurityRisk.CRITICAL})}
            )

    with pytest.raises(ValidationError):
        SOCRuntimeAdapter(host, report.binding, Unsafe()).poll(now=NOW)


@pytest.mark.parametrize("offset", [-301, 1])
def test_stale_or_future_report_not_accepted(offset):
    host, _, _, report = setup()
    report = alter(
        report,
        generated_at=NOW + timedelta(seconds=offset),
        reporting_period_start=NOW + timedelta(seconds=offset),
        reporting_period_end=NOW + timedelta(seconds=offset),
    )
    with pytest.raises(ValueError, match="STALE_OR_FUTURE"):
        adapter(host, report).poll(now=NOW)


def test_two_reports_order_and_cached_health_not_changed_on_conflict():
    host, _, _, report = setup()

    class MutableFixture:
        current = observation(alter(report, agent_health="HEALTHY"))

        def observe(self):
            return self.current

    source = MutableFixture()
    view = SOCRuntimeAdapter(host, report.binding, source)
    assert view.poll(now=NOW).receipt == "ACCEPTED"
    assert view.poll(now=NOW).receipt == "DUPLICATE"
    source.current = observation(alter(source.current.report, agent_health="FAILED"))
    with pytest.raises(ValueError, match="CONFLICT"):
        view.poll(now=NOW)
    assert view.health_check(now=NOW) == "HEALTHY"
    source.current = observation(
        alter(
            report,
            report_id=uuid4(),
            generated_at=NOW - timedelta(seconds=1),
            reporting_period_end=NOW - timedelta(seconds=1),
        )
    )
    with pytest.raises(ValueError, match="OUT_OF_ORDER"):
        view.poll(now=NOW)


def test_common_report_json_has_no_free_form_secret_or_command_fields():
    _, _, _, report = setup()
    payload = json.loads(supported_report(report).model_dump_json())
    assert payload["policy_status"]["restricted_response"] == "UNKNOWN"
    assert "summary" not in payload["assessment_summary"]
    assert "output" not in payload["investigations"][0]
    assert "source_path" not in payload["evidence_references"][0]


def test_fifo_resource_authority_stays_with_confirmed_host_exit():
    host, req, _, report = setup()
    pending = HarnessQueueRequest(harness_id=uuid4(), run_id=uuid4(), limits=req.limits)
    host.submit(pending, Handle())
    view = adapter(host, report)
    assert view.poll(now=NOW).receipt == "ACCEPTED"
    assert host.dispatch_next() is None
    terminal = adapter(host, report, state="EXITED")
    assert terminal.poll(now=NOW).error_code == "SOC_TERMINATION_REQUIRES_HOST_OBSERVER"
    assert host.dispatch_next() is None
    assert host.status(req.request_id).state == "RUNNING"
    host.finish(req.run_id, exit_code=0)  # Only the existing trusted runtime observer may do this.
    assert host.dispatch_next().request == pending
    assert view.poll(now=NOW).error_code == "HOST_OR_SOC_NOT_REPORTABLE"
    assert host.resource_snapshot().reservations.keys() == {pending.run_id}


@pytest.mark.parametrize("state,health", [("FAILED", "FAILED"), ("EXITED", "STOPPED")])
def test_terminal_health_is_reported_without_claiming_os_exit(state, health):
    host, req, _, report = setup()
    view = adapter(host, alter(report, agent_health=health), state=state)
    assert view.poll(now=NOW).agent_health == health
    assert view.status(now=NOW).soc_state == state
    assert host.status(req.request_id).reservation_held
    with pytest.raises(ValidationError, match="HEALTH_CONFLICT"):
        observation(alter(report, agent_health="HEALTHY"), state)


def test_reported_degraded_health_and_unknown_policy_remain_separate():
    host, _, _, report = setup()
    report = alter(report, agent_health="DEGRADED")
    view = adapter(host, report)
    assert view.poll(now=NOW).receipt == "ACCEPTED"
    assert view.health_check(now=NOW) == "DEGRADED"
    assert report.overall_risk == report.policy_status.decision == "UNKNOWN"


def test_invalid_source_and_naive_clock_fail_without_success_record():
    host, _, _, report = setup()

    class Invalid:
        def observe(self):
            return {"private": "untrusted body"}

    view = SOCRuntimeAdapter(host, report.binding, Invalid())
    with pytest.raises(ValueError, match="INVALID_SOC_OBSERVATION"):
        view.poll(now=NOW)
    with pytest.raises(ValueError, match="AWARE_REPORT_CLOCK"):
        view.poll(now=NOW.replace(tzinfo=None))
    assert not len(view.receiver)


def test_unknown_or_unavailable_source_invalidates_cached_healthy_claim():
    from adaptive_agent_harness.porting.soc_runtime import SOCObservationUnavailable

    host, _, _, report = setup()

    class Source:
        current = observation(alter(report, agent_health="HEALTHY"))
        fail = False

        def observe(self):
            if self.fail:
                raise SOCObservationUnavailable("private details not forwarded")
            return self.current

    source = Source()
    view = SOCRuntimeAdapter(host, report.binding, source)
    assert view.poll(now=NOW).receipt == "ACCEPTED"
    assert view.health_check(now=NOW) == "HEALTHY"
    source.current = observation(report, "UNKNOWN")
    assert view.poll(now=NOW).error_code == "SOC_RUNTIME_UNKNOWN"
    assert view.health_check(now=NOW) == "UNKNOWN"
    source.current = observation(alter(report, agent_health="HEALTHY"))
    assert view.poll(now=NOW).receipt == "DUPLICATE"
    source.fail = True
    assert view.poll(now=NOW).error_code == "SOC_REPORT_UNAVAILABLE"
    assert view.status(now=NOW).soc_state == "UNKNOWN"
    assert view.health_check(now=NOW) == "UNKNOWN"
