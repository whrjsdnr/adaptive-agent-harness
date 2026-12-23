"""Full static-to-reporting Mock flow. Agent source must never be imported/executed."""

import hashlib
import json
import socket
import subprocess
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts import Fact, ResourceLimits, known
from adaptive_agent_harness.contracts.connections import (
    CAPABILITIES,
    AuthenticationRequirement,
    ConnectionBinding,
    MockConnectionFixture,
    MockConnectionStep,
)
from adaptive_agent_harness.contracts.data import DataField, DataSchema
from adaptive_agent_harness.contracts.hardware_planning import RequirementReference
from adaptive_agent_harness.contracts.mock_workflow import (
    MockHarnessBehavior,
    MockWorkflowPlan,
    MockWorkflowRequest,
    MockWorkflowReview,
    MockWorkflowSnapshot,
    fingerprint,
)
from adaptive_agent_harness.contracts.reporting import ReportEnvelope
from adaptive_agent_harness.contracts.scheduling import HostResourceAvailability
from adaptive_agent_harness.contracts.security_report import (
    AssessmentSummary,
    ReportEvidenceReference,
    ReportPolicyStatus,
    SecurityReport,
    SOCObservation,
)
from adaptive_agent_harness.orchestration.mock_workflow import (
    MockHarnessWorkflow,
    VirtualWorkflowClock,
)
from adaptive_agent_harness.storage.reporting import MemorySecurityReportStore

START = datetime(2026, 10, 16, tzinfo=UTC)


def alter(model, **fields):
    return type(model).model_validate({**model.model_dump(), **fields})


@pytest.fixture(autouse=True)
def no_executables_or_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Mock E2E must not create a process or socket")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)


def pool(cpu=4.0, ram=2 * 2**30):
    return HostResourceAvailability(
        cpu_cores=known(cpu, "inert Mock pool", "SIMULATED") if cpu is not None else Fact(),
        ram_bytes=known(ram, "inert Mock pool", "SIMULATED") if ram is not None else Fact(),
    )


def coordinator(**kwargs):
    return MockHarnessWorkflow(
        capacity=ResourceLimits(cpu_cores=4.0, ram_bytes=2 * 2**30),
        availability=pool(),
        start=START,
        **kwargs,
    )


def bind(plan):
    bindings = []
    for c in plan.connections.connections:
        if c.requirement_status == "UNKNOWN":
            continue
        bindings.append(
            ConnectionBinding(
                requirement=RequirementReference(
                    requirement_id=c.requirement_id, evidence_id=c.evidence_id
                ),
                source_reference=known("mock://input", "explicit fixture declaration"),
                required_capabilities=known(tuple(CAPABILITIES[c.connection_type]), "fixture"),
                authentication_requirement=AuthenticationRequirement(
                    required=known(False, "fixture"), method=known("NONE", "fixture")
                ),
                data_schema=DataSchema(fields={"value": DataField(type="integer")}),
                artifact_sha256=known("a" * 64, "Mock artifact metadata"),
            )
        )
    return MockHarnessWorkflow.bind(plan, tuple(bindings))


def request(plan, *, behavior=None, failure=False):
    fixtures = tuple(
        MockConnectionFixture(
            connection_id=c.connection_id,
            connection_sha256=fingerprint(c),
            supported_capabilities=c.required_capabilities.value or (),
            steps=(
                MockConnectionStep(
                    outcome="FAILURE" if failure else "SUCCESS",
                    records=({"value": 7},),
                    available=True,
                    api_status=200,
                    tool_exit_code=0,
                    artifact_sha256="a" * 64,
                ),
            ),
        )
        for c in plan.connections.connections
        if c.requirement_status != "UNKNOWN"
    )
    return MockWorkflowRequest(
        plan=plan,
        limits=plan.mock_harness_specification.resource_limits
        if plan.mock_harness_specification
        else ResourceLimits(cpu_cores=2.0, ram_bytes=2**30),
        fixtures=fixtures,
        behavior=behavior or MockHarnessBehavior(),
        soc_revision="e7ffeb957b1ec4baf9ef7d42f1130278f6a4245b",
    )


def review(req):
    return MockWorkflowReview(
        request_sha256=req.digest,
        connection_ids=tuple(f.connection_id for f in req.fixtures),
    )


@pytest.fixture
def prepared(tmp_path, agent, target):
    source = tmp_path / "existing-agent"
    source.mkdir()
    (source / "app.py").write_text(
        'raise RuntimeError("Agent source must never execute")\n'
        'with open("input.csv") as stream: pass\n'
    )
    plan = MockHarnessWorkflow.plan(source, target, operational_requirements=agent.requirements)
    return source, bind(plan)


def begin(prepared, **kwargs):
    _, plan = prepared
    workflow = coordinator(**kwargs)
    req = request(plan)
    key = workflow.submit(req, review(req))
    assert workflow.dispatch_next() == key
    return workflow, key


def observation(workflow, key, *, risk="UNKNOWN", lifecycle="RUNNING", report_id=None):
    binding = workflow.snapshot(key).schedule.source.binding
    refs, assessment, policy = (), AssessmentSummary(), ReportPolicyStatus()
    if risk != "UNKNOWN":
        record = uuid4()
        ref = ReportEvidenceReference(
            reference_id=uuid4(),
            agent_id=binding.agent_id,
            run_id=binding.run_id,
            source_record_id=record,
            source_sha256="b" * 64,
            kind="ASSESSMENT",
            evidence="SIMULATED",
        )
        policy_ref = alter(ref, reference_id=uuid4(), source_record_id=uuid4(), kind="POLICY")
        refs = (ref, policy_ref)
        assessment = AssessmentSummary(
            status="REPORTED",
            assessment_id=record,
            risk=risk,
            evidence_references=(ref.reference_id,),
        )
        policy = ReportPolicyStatus(
            decision="deny",
            write_status="WRITE_DENIED",
            evidence_references=(policy_ref.reference_id,),
        )
    now = workflow.clock.now()
    return SOCObservation(
        runtime_state=lifecycle,
        report=SecurityReport(
            report_id=report_id or uuid4(),
            binding=binding,
            agent_id=binding.agent_id,
            harness_id=binding.harness_id,
            generated_at=now,
            reporting_period_start=now,
            reporting_period_end=now,
            overall_risk=risk,
            assessment_summary=assessment,
            evidence_references=refs,
            policy_status=policy,
            execution_evidence="SIMULATED",
            agent_health={"RUNNING": "HEALTHY", "EXITED": "STOPPED", "FAILED": "FAILED"}.get(
                lifecycle, "UNKNOWN"
            ),
        ),
    )


def envelope(workflow, key, *, sequence=1, obs=None):
    raw = (obs or observation(workflow, key)).model_dump_json()
    return ReportEnvelope(
        source=workflow.snapshot(key).schedule.source,
        sequence=sequence,
        sent_at=workflow.clock.now(),
        payload_json=raw,
        payload_sha256=hashlib.sha256(raw.encode()).hexdigest(),
    )


def test_full_e2e_static_plan_fifo_reports_stale_completion_and_json(prepared):
    source, plan = prepared
    original = (source / "app.py").read_bytes()
    workflow, key = begin(prepared)
    assert plan.agent.requirement_analysis and plan.hardware.options
    assert plan.hardware.compatibility.report.verdict == "UNKNOWN"
    state = workflow.snapshot(key)
    assert state.execution_status == "RUNNING" and state.queue.reservation_held
    assert state.connection_validation.status == "UNKNOWN"
    assert any(r.status == "MOCK_PASS" for r in state.connection_validation.results)
    assert not state.context.real_execution_authorized
    assert workflow.host.resource_snapshot().reserved_cpu_cores == 2
    workflow.tick()
    assert state.security_report_id is None
    workflow.clock.advance(60)
    obs = observation(workflow, key, risk="high")
    workflow.set_observation(key, obs)
    state = workflow.tick()[0]
    assert state.reporting.freshness == "FRESH"
    assert state.reporting.current_risk == "high"
    assert state.reporting.current_health == "HEALTHY"
    assert state.security_report_id == obs.report.report_id
    assert state.schedule.next_sequence == 2
    assert obs.report.policy_status.write_status == "WRITE_DENIED"
    assert obs.report.policy_status.restricted_response == "UNKNOWN"
    assert all(m.status == "UNKNOWN" for m in obs.report.model_results)
    workflow.clock.advance(66)  # Caller omits tick: no fake report is produced.
    state = workflow.snapshot(key)
    assert state.reporting.freshness == "STALE"
    assert state.reporting.current_risk == "UNKNOWN"
    assert state.reporting.reported_risk == "high"
    assert state.queue.reservation_held
    workflow.set_observation(key, observation(workflow, key, risk="low"))
    assert workflow.tick()[0].reporting.freshness == "FRESH"
    final = workflow.complete(key)
    assert final.execution_status == "COMPLETED"
    assert not workflow.host.resource_snapshot().reservations
    assert not final.queue.reservation_held
    assert final.verification_status == "UNKNOWN" and final.execution_evidence == "SIMULATED"
    assert final.audit_integrity == "NOT_VERIFIED"
    assert MockWorkflowSnapshot.model_validate_json(final.model_dump_json()) == final
    assert MockWorkflowPlan.model_validate_json(plan.model_dump_json()) == plan
    assert [e.stage for e in final.events[:5]] == [
        "ANALYSIS",
        "HARDWARE",
        "CONNECTION_PLAN",
        "MOCK_VALIDATION",
        "QUEUE",
    ]
    assert final.events[-1].stage == "FINISH"
    final = workflow.tick()[0]  # Explicitly observe the Host exit and stop report scheduling.
    assert final.schedule.state == "STOPPED"
    audit = workflow.collector.store.audit()
    assert {"ACCEPTED", "MISSED"} <= {e.code for e in audit}
    assert all(e.audit_integrity == "NOT_VERIFIED" for e in audit)
    assert (source / "app.py").read_bytes() == original
    assert not (source / "input.csv").exists()
    (source.parent / "mock-e2e-result.json").write_text(final.model_dump_json(indent=2))
    (source.parent / "mock-report-audit.json").write_text(
        json.dumps([e.model_dump(mode="json") for e in audit], indent=2)
    )


def test_connections_unknown_are_never_treated_as_mock_success(prepared):
    _, bound = prepared
    workflow = coordinator()
    # Remove bindings by regenerating the exact plan for this source/Agent identity.
    from adaptive_agent_harness.porting.manager import PortingManager

    connections = PortingManager().plan_connection_contracts(
        bound.agent, bound.target, bound.hardware
    )
    context = alter(bound.context, connection_plan_sha256=fingerprint(connections))
    plan = alter(bound, context=context, connections=connections)
    req = request(plan)
    with pytest.raises(ValueError, match="WORKFLOW_MOCK_CONNECTION_NOT_PASSED"):
        workflow.submit(req, review(req))
    assert not workflow.host.requests() and not workflow.host.resource_snapshot().reservations


@pytest.mark.parametrize("field", ["request_sha256", "connection_ids"])
def test_missing_or_stale_review_does_not_enqueue(prepared, field):
    _, plan = prepared
    workflow, req = coordinator(), request(plan)
    declaration = alter(review(req), **{field: "a" * 64 if field == "request_sha256" else ()})
    with pytest.raises(ValueError, match="MOCK_REVIEW_MISMATCH|UNREVIEWED_MOCK_CONNECTION"):
        workflow.submit(req, declaration)
    assert workflow.host.requests() == ()


def test_wrong_fixture_hash_is_rejected_before_queue(prepared):
    _, plan = prepared
    workflow, req = coordinator(), request(plan)
    req = alter(
        req, fixtures=(alter(req.fixtures[0], connection_sha256="c" * 64), *req.fixtures[1:])
    )
    with pytest.raises(ValueError, match="MOCK_FIXTURE_CONTEXT_MISMATCH"):
        workflow.submit(req, review(req))
    assert not workflow.host.requests()


def test_failed_connection_does_not_enqueue(prepared):
    _, plan = prepared
    workflow, req = coordinator(), request(plan, failure=True)
    with pytest.raises(ValueError, match="WORKFLOW_MOCK_CONNECTION_NOT_PASSED"):
        workflow.submit(req, review(req))
    assert not workflow.host.requests()


@pytest.mark.parametrize("change", ["target", "evidence", "source"])
def test_source_target_and_evidence_fingerprints_gate_all_next_steps(prepared, change):
    source, plan = prepared
    workflow, req = coordinator(), request(plan)
    key = workflow.submit(req, review(req))
    if change == "source":
        (source / "app.py").write_text('raise RuntimeError("changed inert source")\n')
    else:
        altered = plan.model_copy(
            update={"target": alter(plan.target, name="different target")}
            if change == "target"
            else {"context": alter(plan.context, requirement_report_sha256="f" * 64)}
        )
        with pytest.raises(ValueError, match="WORKFLOW_CONTEXT_MISMATCH"):
            workflow.validate(altered)
        return
    with pytest.raises(ValueError, match="WORKFLOW_SOURCE_OR_EVIDENCE_CHANGED"):
        workflow.dispatch_next()
    assert workflow.snapshot(key).execution_status == "QUEUED"
    assert not workflow.host.resource_snapshot().reservations
    # Source change cannot prevent safe cancellation of an already queued request.
    assert workflow.cancel(key).execution_status == "CANCELLED"


def test_target_insufficient_is_blocked_even_with_updated_context(prepared, agent):
    source, old = prepared
    target = alter(
        old.target,
        hardware=alter(
            old.target.hardware,
            resources=alter(old.target.hardware.resources, cpu_cores=known(1, "declared target")),
        ),
    )
    plan = bind(
        MockHarnessWorkflow.plan(source, target, operational_requirements=agent.requirements)
    )
    req, workflow = request(plan), coordinator()
    assert plan.hardware.compatibility.report.verdict == "UNSUPPORTED"
    with pytest.raises(ValueError, match="WORKFLOW_HARDWARE_UNSUPPORTED"):
        workflow.submit(req, review(req))
    assert workflow.host.requests() == ()


@pytest.mark.parametrize(
    "availability", [pool(cpu=None), pool(ram=None), pool(cpu=0.0), pool(ram=0)]
)
def test_unknown_or_insufficient_pool_waits_without_start(prepared, availability):
    _, plan = prepared
    workflow, req = coordinator(), request(plan)
    workflow.host.update_availability(availability)
    key = workflow.submit(req, review(req))
    assert workflow.dispatch_next() is None
    assert workflow.snapshot(key).execution_status == "QUEUED"
    workflow.clock.advance(100)
    assert workflow.tick()[0].schedule.state == "PAUSED"
    assert not workflow.host.resource_snapshot().reservations
    assert workflow.cancel(key).execution_status == "CANCELLED"


def test_fifo_shared_reservation_cancel_and_next_start(prepared):
    _, plan = prepared
    workflow = coordinator()
    keys = []
    for _ in range(3):
        context = alter(plan.context, workflow_id=uuid4(), run_id=uuid4(), request_id=uuid4())
        req = request(alter(plan, context=context))
        keys.append(workflow.submit(req, review(req)))
    a, b, c = keys
    assert workflow.dispatch_next() == a
    assert workflow.dispatch_next() is None
    assert workflow.cancel(b).execution_status == "CANCELLED"
    assert workflow.host.resource_snapshot().reserved_cpu_cores == 2
    workflow.complete(a)
    assert workflow.dispatch_next() == c
    assert workflow.cancel(c).execution_status == "CANCELLED"
    assert workflow.cancel(c).execution_status == "CANCELLED"
    assert not workflow.host.resource_snapshot().reservations


def test_start_failure_cleanup_does_not_start_next_automatically(prepared):
    _, plan = prepared
    workflow = coordinator()
    req = request(plan, behavior=MockHarnessBehavior(start_fails=True))
    key = workflow.submit(req, review(req))
    assert workflow.dispatch_next() == key
    assert workflow.snapshot(key).execution_status == "FAILED"
    assert not workflow.host.resource_snapshot().reservations
    assert workflow.tick()[0].security_report_id is None


def test_unconfirmed_host_stop_retains_reservation_and_blocks_completion(prepared):
    _, plan = prepared
    workflow = coordinator()
    req = request(plan, behavior=MockHarnessBehavior(stop_confirmed=False))
    key = workflow.submit(req, review(req))
    workflow.dispatch_next()
    assert workflow.cancel(key).execution_status == "UNKNOWN"
    assert workflow.tick()[0].schedule.state == "HOST_UNKNOWN"
    assert workflow.snapshot(key).queue.reservation_held
    with pytest.raises(ValueError, match="MOCK_TERMINATION_NOT_CONFIRMED"):
        workflow.complete(key)
    assert workflow.cancel(key).queue.reservation_held


def test_missing_report_becomes_stale_with_resources_unchanged(prepared):
    workflow, key = begin(prepared)
    workflow.clock.advance(60)
    assert workflow.tick()[0].security_report_id is None
    workflow.clock.advance(6)
    state = workflow.tick()[0]
    assert state.reporting.freshness == "STALE"
    assert state.reporting.current_risk == "UNKNOWN" and state.queue.reservation_held


def test_lost_ack_retransmits_same_report_without_refreshing_liveness(prepared):
    workflow, key = begin(prepared, transport_faults=("DROP_ACK",))
    workflow.clock.advance(60)
    obs = observation(workflow, key)
    workflow.set_observation(key, obs)
    first = workflow.tick()[0]
    assert first.schedule.state == "RETRYING" and first.security_report_id == obs.report.report_id
    accepted = first.reporting.last_success_at
    workflow.clock.advance(5)
    final = workflow.tick()[0]
    assert final.schedule.state == "ACTIVE"
    assert final.reporting.last_success_at == accepted
    assert len(workflow.collector.store.reports) == 1
    assert "DELIVERY_DUPLICATE" in {e.code for e in workflow.collector.store.audit()}
    assert final.queue.reservation_held


def test_ack_loss_retry_budget_is_bounded_and_does_not_free_resources(prepared):
    workflow, key = begin(prepared, transport_faults=("DROP_ACK", "DROP_ACK"))
    workflow.clock.advance(60)
    workflow.set_observation(key, observation(workflow, key))
    workflow.tick()
    workflow.clock.advance(5)
    state = workflow.tick()[0]
    assert state.schedule.state == "DELIVERY_UNKNOWN"
    pending = state.schedule.pending_envelope_id
    workflow.clock.advance(120)
    assert workflow.tick()[0].schedule.pending_envelope_id == pending
    assert state.queue.reservation_held


def test_report_duplicate_tamper_sequence_and_foreign_binding(prepared):
    workflow, key = begin(prepared)
    item = envelope(workflow, key)
    assert workflow.collector.receive(item).code == "ACCEPTED"
    assert workflow.collector.receive(item).code == "DELIVERY_DUPLICATE"
    tampered = item.model_copy(update={"payload_json": item.payload_json + " "})
    assert workflow.collector.receive(tampered).status == "NACK"
    conflict = envelope(workflow, key, sequence=1)
    assert workflow.collector.receive(conflict).code == "SEQUENCE_CONFLICT"
    assert workflow.collector.receive(envelope(workflow, key, sequence=3)).code == "SEQUENCE_GAP"
    obs = observation(workflow, key)
    foreign_binding = alter(obs.report.binding, agent_source_sha256="f" * 64)
    with pytest.raises(ValueError, match="WORKFLOW_REPORT_BINDING_MISMATCH"):
        workflow.set_observation(key, alter(obs, report=alter(obs.report, binding=foreign_binding)))
    assert workflow.snapshot(key).queue.reservation_held


@pytest.mark.parametrize("lifecycle", ["EXITED", "FAILED", "UNKNOWN"])
def test_soc_lifecycle_is_not_host_termination(prepared, lifecycle):
    workflow, key = begin(prepared)
    workflow.clock.advance(60)
    workflow.set_observation(key, observation(workflow, key, lifecycle=lifecycle))
    state = workflow.tick()[0]
    assert state.security_report_id is None
    assert state.reporting.execution_state == "UNKNOWN" and state.queue.reservation_held
    assert state.execution_status == "RUNNING"  # Host state is separately preserved.


class FailingAuditStore(MemorySecurityReportStore):
    fail = False

    def append(self, **kwargs):
        if self.fail:
            raise RuntimeError("Fixed fixture failure, never raw private diagnostics")
        return super().append(**kwargs)


def test_audit_failure_has_no_partial_report_or_resource_release(prepared):
    store = FailingAuditStore()
    workflow, key = begin(prepared, store=store)
    workflow.clock.advance(60)
    obs = observation(workflow, key)
    workflow.set_observation(key, obs)
    before = store.audit()
    store.fail = True
    state = workflow.tick()[0]
    assert state.schedule.last_error == "AUDIT_UNAVAILABLE"
    assert state.security_report_id is None and len(store.reports) == 0
    assert store.audit() == before and state.queue.reservation_held
    store.fail = False
    assert workflow.cancel(key).execution_status == "CANCELLED"


def test_registration_audit_failure_cancels_queue_fail_closed(prepared):
    _, plan = prepared
    store = FailingAuditStore()
    store.fail = True
    workflow, req = coordinator(store=store), request(plan)
    with pytest.raises(ValueError, match="WORKFLOW_REPORT_REGISTRATION_FAILED"):
        workflow.submit(req, review(req))
    assert workflow.snapshot(plan.context.workflow_id).execution_status == "CANCELLED"
    assert workflow.dispatch_next() is None
    assert not workflow.host.resource_snapshot().reservations


@pytest.mark.parametrize(
    "field,value",
    [
        ("verification_status", "VERIFIED"),
        ("real_execution_authorized", True),
        ("execution_evidence", "MEASURED"),
    ],
)
def test_simulated_contract_cannot_claim_verified_or_real(prepared, field, value):
    _, plan = prepared
    with pytest.raises(ValidationError):
        alter(plan.context, **{field: value})


def test_request_and_workflow_duplicate_limits_and_history(prepared):
    _, plan = prepared
    workflow, req = coordinator(max_workflows=1), request(plan)
    key = workflow.submit(req, review(req))
    with pytest.raises(ValueError, match="DUPLICATE_WORKFLOW"):
        workflow.submit(req, review(req))
    workflow.cancel(key)
    context = alter(plan.context, workflow_id=uuid4(), run_id=uuid4(), request_id=uuid4())
    second = request(alter(plan, context=context))
    with pytest.raises(ValueError, match="WORKFLOW_CAPACITY"):
        workflow.submit(second, review(second))
    assert workflow.snapshot(key).execution_status == "CANCELLED"


def test_request_resource_change_requires_new_review(prepared):
    _, plan = prepared
    workflow, req = coordinator(), request(plan)
    changed = alter(req, limits=ResourceLimits(cpu_cores=3.0, ram_bytes=2**30))
    with pytest.raises(ValueError, match="MOCK_REVIEW_MISMATCH"):
        workflow.submit(changed, review(req))


@pytest.mark.parametrize("cpu,ram", [(1.0, 2**30), (9.0, 2**30), (2.0, None)])
def test_budget_outside_target_or_missing_is_not_executed(prepared, cpu, ram):
    _, plan = prepared
    workflow, req = coordinator(), request(plan)
    req = alter(req, limits=ResourceLimits(cpu_cores=cpu, ram_bytes=ram))
    with pytest.raises(
        ValueError, match="WORKFLOW_RESOURCE_OUT_OF_RANGE|WORKFLOW_RESOURCE_UNKNOWN"
    ):
        workflow.submit(req, review(req))
    assert not workflow.host.requests()


def test_virtual_clock_and_contract_json_preserve_legacy_plan(prepared):
    _, plan = prepared
    raw = json.loads(plan.model_dump_json())
    assert raw["context"]["harness_specification_kind"] == "HARDWARE_HARNESS_PLAN"
    assert raw["hardware"]["execution_authorized"] is False
    with pytest.raises(ValueError, match="AWARE_VIRTUAL_CLOCK_REQUIRED"):
        VirtualWorkflowClock(datetime(2026, 1, 1))
    clock = VirtualWorkflowClock(START)
    with pytest.raises(ValueError, match="INVALID_VIRTUAL_CLOCK_ADVANCE"):
        clock.advance(-1)


def test_all_eight_mock_connection_types_in_one_workflow(tmp_path, agent, target):
    (tmp_path / "app.py").write_text(
        'raise RuntimeError("never execute")\n'
        "import requests\nimport subprocess\nimport grpc\nimport joblib\n"
        'with open("input.csv") as f: pass\n'
        'with open("output.json", "w") as f: pass\n'
        'requests.get("https://never-connect.invalid")\n'
        'subprocess.run(["never-run"])\n'
        'grpc.insecure_channel("never-connect.invalid")\n'
        'joblib.load("never-load.joblib")\n'
    )
    plan = bind(
        MockHarnessWorkflow.plan(tmp_path, target, operational_requirements=agent.requirements)
    )
    workflow, req = coordinator(), request(plan)
    key = workflow.submit(req, review(req))
    assert workflow.dispatch_next() == key
    state = workflow.snapshot(key)
    passed = {
        r.connection_id for r in state.connection_validation.results if r.status == "MOCK_PASS"
    }
    assert {
        c.connection_type for c in plan.connections.connections if c.connection_id in passed
    } == {
        "DATA_SOURCE",
        "DATA_SINK",
        "API",
        "TOOL",
        "SERVICE",
        "MODEL_ARTIFACT",
        "FILESYSTEM",
        "NETWORK",
    }
    assert state.connection_validation.status == "UNKNOWN"
    assert workflow.complete(key).execution_status == "COMPLETED"
    assert set(p.name for p in tmp_path.iterdir()) == {"app.py"}


def test_recomputed_hash_does_not_approve_forged_hardware_or_connections(prepared):
    _, plan = prepared
    hardware = plan.hardware.model_copy(
        update={
            "python_versions": ("3.12.99",),
        }
    )
    forged = alter(
        plan,
        hardware=hardware,
        context=alter(plan.context, harness_specification_sha256=fingerprint(hardware)),
    )
    with pytest.raises(ValueError, match="HARNESS_PLANNING_CONTEXT_MISMATCH"):
        MockHarnessWorkflow.validate(forged)
    row = plan.connections.connections[0]
    connections = plan.connections.model_copy(
        update={
            "connections": (
                row.model_copy(update={"access_granted": True}),
                *plan.connections.connections[1:],
            ),
        }
    )
    forged = plan.model_copy(
        update={
            "connections": connections,
            "context": alter(plan.context, connection_plan_sha256=fingerprint(connections)),
        }
    )
    with pytest.raises(ValidationError):
        MockHarnessWorkflow.validate(forged)


def test_configuration_only_change_invalidates_evidence_not_legacy_source(tmp_path, agent, target):
    (tmp_path / "app.py").write_text('raise RuntimeError("never run")\n')
    config = tmp_path / "agent.toml"
    config.write_text('[service]\nendpoint="mock://first"\n')
    plan = MockHarnessWorkflow.plan(
        tmp_path,
        target,
        operational_requirements=agent.requirements,
        configuration_files=("agent.toml",),
    )
    workflow, req = coordinator(), request(bind(plan))
    key = workflow.submit(req, review(req))
    config.write_text('[service]\nendpoint="mock://second"\n')
    fresh = MockHarnessWorkflow.plan(
        tmp_path,
        target,
        operational_requirements=agent.requirements,
        configuration_files=("agent.toml",),
    )
    assert plan.agent.source.content_sha256 == fresh.agent.source.content_sha256
    with pytest.raises(ValueError, match="WORKFLOW_SOURCE_OR_EVIDENCE_CHANGED"):
        workflow.dispatch_next()
    assert workflow.cancel(key).execution_status == "CANCELLED"


def test_source_change_after_start_blocks_reports_but_allows_safe_cleanup(prepared):
    source, _ = prepared
    workflow, key = begin(prepared)
    (source / "app.py").write_text('raise RuntimeError("changed inert source")\n')
    workflow.clock.advance(60)
    with pytest.raises(ValueError, match="WORKFLOW_SOURCE_OR_EVIDENCE_CHANGED"):
        workflow.tick()
    assert len(workflow.collector.store.reports) == 0
    assert workflow.snapshot(key).queue.reservation_held
    assert workflow.cancel(key).execution_status == "CANCELLED"
    assert not workflow.host.resource_snapshot().reservations


def test_reserved_cancellation_releases_exactly_once(prepared):
    _, plan = prepared
    workflow, req = coordinator(), request(plan)
    key = workflow.submit(req, review(req))
    assert workflow.host.reserve_next().state == "RESERVED"
    assert workflow.cancel(key).execution_status == "CANCELLED"
    assert workflow.cancel(key).execution_status == "CANCELLED"
    assert not workflow.host.resource_snapshot().reservations


def test_nonzero_exit_is_simulated_failure_not_success(prepared):
    workflow, key = begin(prepared)
    state = workflow.complete(key, exit_code=7)
    assert state.execution_status == "FAILED" and state.queue.exit_code == 7
    assert not state.queue.reservation_held
    with pytest.raises(ValueError, match="MOCK_TERMINATION_NOT_CONFIRMED"):
        workflow.complete(key)
    assert workflow.tick()[0].schedule.state == "STOPPED"


def test_completed_host_rejects_late_reports_and_cannot_restart(prepared):
    workflow, key = begin(prepared)
    late = envelope(workflow, key)
    workflow.complete(key)
    assert workflow.collector.receive(late).code == "HOST_NOT_RUNNING"
    assert workflow.dispatch_next() is None
    assert not workflow.host.resource_snapshot().reservations


def test_event_history_capacity_keeps_terminal_cleanup_available(prepared):
    workflow, key = begin(prepared, max_events=10)
    # A short reporting period lets the real scheduler fill the bounded trace without sleeps.
    identity = workflow.snapshot(key).schedule.source
    workflow.scheduler.change_period(identity.source_id, 1)
    for _ in range(2):
        workflow.clock.advance(1)
        workflow.set_observation(key, observation(workflow, key))
        workflow.tick()
    with pytest.raises(ValueError, match="WORKFLOW_EVENT_CAPACITY"):
        workflow.tick()
    state = workflow.cancel(key)
    assert state.execution_status == "CANCELLED" and len(state.events) <= 10
    assert not workflow.host.resource_snapshot().reservations
    assert workflow.tick()[0].schedule.state == "STOPPED"
    assert len(workflow.snapshot(key).events) == 10
    assert workflow.tick()[0].schedule.state == "STOPPED"


def test_review_includes_business_timestamps_and_fixture_payload(prepared):
    _, plan = prepared
    workflow, req = coordinator(), request(plan)
    step = req.fixtures[0].steps[0]
    original = alter(step, records=({"value": 7, "schema_version": "1.0", "created_at": "first"},))
    req = alter(req, fixtures=(alter(req.fixtures[0], steps=(original,)), *req.fixtures[1:]))
    changed = alter(
        original, records=({"value": 7, "schema_version": "1.0", "created_at": "second"},)
    )
    changed_req = alter(req, fixtures=(alter(req.fixtures[0], steps=(changed,)), *req.fixtures[1:]))
    assert changed_req.digest != req.digest
    with pytest.raises(ValueError, match="MOCK_REVIEW_MISMATCH"):
        workflow.submit(changed_req, review(req))
    assert not workflow.host.requests()


def test_new_sequence_with_same_report_never_resets_stale_deadline(prepared):
    workflow, key = begin(prepared)
    workflow.clock.advance(60)
    workflow.set_observation(key, observation(workflow, key))
    first = workflow.tick()[0]
    workflow.clock.advance(66)
    second = workflow.tick()[0]
    assert second.schedule.next_sequence == 3
    assert second.reporting.freshness == "STALE"
    assert second.reporting.last_success_at == first.reporting.last_success_at
    assert second.security_report_id == first.security_report_id
    assert len(workflow.collector.store.reports) == 1 and second.queue.reservation_held


def test_snapshot_rejects_foreign_validation_and_security_report_ids(prepared):
    workflow, key = begin(prepared)
    state = workflow.snapshot(key)
    with pytest.raises(ValidationError, match="WORKFLOW_VALIDATION_CONTEXT_MISMATCH"):
        alter(
            state, connection_validation=alter(state.connection_validation, target_sha256="f" * 64)
        )
    with pytest.raises(ValidationError, match="WORKFLOW_REPORT_ID_MISMATCH"):
        alter(state, security_report_id=uuid4())


def test_unknown_stop_after_start_failure_retains_reservation(prepared):
    _, plan = prepared
    workflow = coordinator()
    req = request(plan, behavior=MockHarnessBehavior(start_fails=True, stop_confirmed=False))
    key = workflow.submit(req, review(req))
    workflow.dispatch_next()
    assert workflow.snapshot(key).execution_status == "UNKNOWN"
    assert workflow.snapshot(key).queue.reservation_held
    assert workflow.cancel(key).queue.reservation_held
    with pytest.raises(ValueError, match="MOCK_TERMINATION_NOT_CONFIRMED"):
        workflow.complete(key)


def test_forged_target_hash_cannot_reuse_hardware_plan(prepared):
    _, plan = prepared
    target = alter(plan.target, name="another target snapshot")
    context = alter(plan.context, target_sha256=fingerprint(target))
    forged = alter(plan, target=target, context=context)
    with pytest.raises(ValueError, match="HARNESS_PLANNING_CONTEXT_MISMATCH"):
        MockHarnessWorkflow.validate(forged)
