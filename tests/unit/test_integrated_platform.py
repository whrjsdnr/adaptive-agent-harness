"""Offline orchestration fault injection; no Docker execution/performance evidence."""

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from tests.unit.test_managed_execution import ControlledDocker

from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.harness import SecuritySettings
from adaptive_agent_harness.contracts.integration import (
    IntegratedExecutionRequest,
    IntegrationAction,
    IntegrationApproval,
    PlatformConfiguration,
)
from adaptive_agent_harness.contracts.managed_execution import ManagedExecutionApproval
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.runtime import BaselinePlan, ExecutionApproval
from adaptive_agent_harness.contracts.scheduling import HostResourceAvailability
from adaptive_agent_harness.orchestration.platform import IntegratedHarnessPlatform
from adaptive_agent_harness.porting.manager import PortingManager
from adaptive_agent_harness.porting.onboarding import verify_onboarding
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


class InjectedRuntime(ControlledDocker):
    def preflight(self):
        info = super().preflight() | {"ID": "fixture-daemon"}
        self.daemon_observer(info)
        return info

    def build(self, *args):
        value = super().build(*args)
        self.image_observer(value)
        return value

    def inspect(self, name):
        result = super().inspect(name)
        result.update(
            Id="container-id", Image="sha256:" + "d" * 64, Config={"Labels": self.additional_labels}
        )
        return result


@pytest.fixture
def integrated(container_inputs, tmp_path):
    agent, target, host, _, request = container_inputs
    limits = ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2)
    request = request.model_copy(
        update={
            "resource_limits": limits,
            "security": SecuritySettings(
                user_id=10001,
                group_id=10001,
                pids_limit=16,
                read_only_rootfs_compatible=known(True, "fixture"),
            ),
        }
    )
    root = tmp_path / "packages"
    root.mkdir()
    record = PortingManager().onboard_agent(
        Path(agent.source.root),
        host=host,
        target=target,
        request=request,
        requirements=agent.requirements,
        output_root=root,
    )
    output = tmp_path / "results"
    output.mkdir(mode=0o700)
    plan = BaselinePlan(
        input_sha256="a" * 64, expected_stdout="ok\n", timeout_seconds=5, build_timeout_seconds=10
    )
    manifest = json.loads((Path(record.package_directory) / "manifest.json").read_text())
    approval = ExecutionApproval(
        approval_id=uuid4(),
        approved_by="offline fixture only",
        mode="TRUSTED_LOCAL_TRIAL",
        agent_source_sha256=record.context.source_sha256,
        source_bundle_sha256=manifest["source_bundle_sha256"],
        specification_sha256=record.context.harness_specification_sha256,
        manifest_sha256=record.context.package_sha256,
        reviewed_unknowns=record.specification.unknowns,
    )
    runtime_approval = ManagedExecutionApproval(
        execution=approval,
        run_id=uuid4(),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
        implementation_sha256="b" * 64,
        docker_sha256="c" * 64,
        base_image_id="sha256:" + "d" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        allow_shared_user_namespace=True,
    )
    context = record.context.model_copy(
        update={"run_id": runtime_approval.run_id, "execution_approval_id": approval.approval_id}
    )
    values = dict(
        context=context,
        baseline_plan=plan,
        runtime_approval=runtime_approval,
        output_directory=str(output),
    )
    # Approval issuance is test-only. Production plans require a trusted operator.
    subject = content_hash(
        {k: v.model_dump(mode="json") if hasattr(v, "model_dump") else v for k, v in values.items()}
        | {"schema_version": "1.0"}
    )
    execution = IntegratedExecutionRequest(
        **values,
        approvals=tuple(
            IntegrationApproval(
                status="APPROVED",
                action=action,
                subject_sha256=subject,
                approved_by="offline fixture",
                expires_at=runtime_approval.expires_at,
            )
            for action in (
                IntegrationAction.BUILD,
                IntegrationAction.EXECUTE,
                IntegrationAction.TERMINATE,
            )
        ),
    )
    execution.require_execution()
    private = tmp_path / "state"
    private.mkdir(mode=0o700)
    store = SQLiteHarnessStateStore(private / "state.db")
    availability = HostResourceAvailability(
        cpu_cores=known(1.0, "fixture pool"), ram_bytes=known(128 * 1024**2, "fixture pool")
    )
    runtime = InjectedRuntime()
    platform = IntegratedHarnessPlatform(
        store,
        PlatformConfiguration(capacity=limits, require_separate_user_namespace=False),
        availability=availability,
        runtime_factory=lambda _: runtime,
    )
    platform.register(record)
    yield platform, execution, record, runtime, availability
    runtime.exited.set()
    platform.close()
    store.close()


def test_onboarding_does_not_execute_agent(integrated):
    platform, _, record, runtime, _ = integrated
    assert record.context.verification_level == "STATIC_VERIFIED"
    assert record.environment.readiness == "TRIAL_IMAGE_REQUIRED"
    assert not runtime.calls
    assert platform.store.load().registrations == (record,)


def test_fifo_receipt_before_resource_return(integrated):
    platform, execution, _, runtime, availability = integrated
    request = platform.submit(execution)
    assert not runtime.calls
    assert platform.dispatch_next(availability=availability).state == "RUNNING"
    assert platform.store.load().runs[0].approval_consumed
    assert platform.host.resource_snapshot().reserved_cpu_cores == 1
    runtime.exited.set()
    assert platform._handles[execution.context.run_id]._done.wait(3)
    receipt = platform.poll(execution.context.run_id)
    assert receipt is not None
    saved = platform.store.load()
    assert saved.runs[0].benchmark == receipt.result.benchmark
    assert (
        saved.runs[0].receipt_sha256
        == hashlib.sha256(Path(saved.runs[0].receipt_path).read_bytes()).hexdigest()
    )
    assert platform.host.status(request).state == "COMPLETED"
    assert not saved.host.reservations


def test_source_change_blocks_dispatch_without_consuming(integrated):
    platform, execution, record, runtime, availability = integrated
    platform.submit(execution)
    (Path(record.agent.source.root) / "app.py").write_text("pass\n")
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        platform.dispatch_next(availability=availability)
    assert not runtime.calls
    assert not platform.store.load().runs[0].approval_consumed


def test_privilege_and_output_tampering_blocked(integrated):
    platform, execution, _, runtime, _ = integrated
    changed = execution.model_copy(update={"output_directory": "/tmp/other"})
    with pytest.raises(ValueError, match="APPROVAL_SCOPE"):
        platform.submit(changed)
    assert not runtime.calls
    with pytest.raises(ValueError, match="MUTATION_INTERFACE"):
        platform.host.reserve_next()


def test_restart_preserves_queued_request_without_execution(integrated):
    platform, execution, _, runtime, _ = integrated
    platform.submit(execution)
    platform.close()
    recovered = IntegratedHarnessPlatform.resume(platform.store, runtime_factory=lambda _: runtime)
    assert len(recovered.host.queue()) == 1
    assert not runtime.calls
    assert not recovered.store.load().runs[0].approval_consumed
    recovered.close()


def test_checkpoint_failure_blocks_further_operations(integrated, monkeypatch):
    platform, execution, _, runtime, availability = integrated
    platform.submit(execution)

    def fail(*args, **kwargs):
        raise OSError("fixture disk failure")

    monkeypatch.setattr(platform.store, "save", fail)
    with pytest.raises(OSError):
        platform.dispatch_next(availability=availability)
    assert not runtime.calls
    with pytest.raises(ValueError, match="SESSION_UNAVAILABLE"):
        platform.cancel(execution.context.run_id)


def test_readiness_does_not_imply_separate_namespace(integrated):
    platform, execution, _, runtime, _ = integrated
    platform.configuration = platform.configuration.model_copy(
        update={"require_separate_user_namespace": True}
    )
    with pytest.raises(ValueError, match="USER_NAMESPACE_UNVERIFIED"):
        platform.submit(execution)
    assert not runtime.calls


def test_unapproved_or_replayed_run_blocked(integrated):
    platform, execution, _, runtime, _ = integrated
    execution = execution.model_copy(update={"approvals": execution.approvals[:2]})
    with pytest.raises(ValueError):
        platform.submit(execution)
    assert not runtime.calls


def test_source_hardlink_rejected(integrated, tmp_path):
    platform, _, record, _, _ = integrated
    source = Path(record.agent.source.root)
    os.link(source / "app.py", tmp_path / "linked.py")
    with pytest.raises(ValueError, match="LINK_OR_SPECIAL"):
        verify_onboarding(platform.porting, record)


def reticket(template, *, plan=None):
    plan = plan or template.baseline_plan
    permit = template.runtime_approval.model_copy(
        update={"run_id": uuid4(), "plan_sha256": content_hash(plan.model_dump(mode="json"))}
    )
    context = template.context.model_copy(update={"run_id": permit.run_id})
    values = {
        **template.model_dump(),
        "context": context,
        "baseline_plan": plan,
        "runtime_approval": permit,
    }
    subject = content_hash(
        {
            k: v.model_dump(mode="json") if hasattr(v, "model_dump") else v
            for k, v in values.items()
            if k != "approvals"
        }
    )
    values["approvals"] = tuple(
        IntegrationApproval(
            status="APPROVED",
            action=a.action,
            subject_sha256=subject,
            approved_by="offline fixture only",
            expires_at=permit.expires_at,
        )
        for a in template.approvals
    )
    return IntegratedExecutionRequest.model_validate(values)


def test_host_backed_baseline_preserves_warmup_and_repetition(integrated):
    from adaptive_agent_harness.orchestration.host_runner import HostBaselineRunner

    platform, execution, record, runtime, availability = integrated
    runtime.exited.set()
    master = execution.baseline_plan.model_copy(update={"repetitions": 2, "warmups": 1})
    tickets = tuple(
        reticket(
            execution,
            plan=BaselinePlan.model_validate(
                {
                    **master.model_dump(),
                    "repetitions": 1,
                    "warmups": 0,
                    "measurement_repetition": 1 if index == 0 else index,
                    "measurement_warmup": index == 0,
                }
            ),
        )
        for index in range(3)
    )
    runner = HostBaselineRunner(platform, tickets, availability=lambda: availability)
    results = runner.run(
        Path(record.package_directory),
        approval=execution.runtime_approval.execution,
        agent=record.agent,
        host=record.host,
        target=record.target,
        plan=master,
    )
    assert len(results) == 3
    assert [r.benchmark.conditions.warmup for r in results] == [True, False, False]
    assert [r.benchmark.conditions.repetition for r in results] == [1, 1, 2]
    assert len(platform.store.load().runs) == 3
    assert not platform.host.resource_snapshot().reservations
    with pytest.raises(ValueError, match="TICKET_REQUIRED"):
        runner.run(
            Path(record.package_directory),
            approval=execution.runtime_approval.execution,
            agent=record.agent,
            host=record.host,
            target=record.target,
            plan=master,
        )


def test_restart_with_active_process_retains_reservation_and_no_restart(integrated):
    platform, execution, _, runtime, availability = integrated
    platform.submit(execution)
    platform.dispatch_next(availability=availability)
    handle = platform._handles[execution.context.run_id]
    # Detach only simulates loss of the host process. No claim of an actual crash.
    platform.close()
    runtime.exited.set()
    assert handle._done.wait(3)
    recovered = IntegratedHarnessPlatform.resume(platform.store, runtime_factory=lambda _: runtime)
    assert recovered.host.resource_snapshot().reserved_cpu_cores == 1
    assert recovered.host.list()[0].state == "UNKNOWN"
    starts = runtime.calls.count("start")
    assert recovered.poll(execution.context.run_id) is not None
    assert recovered.host.resource_snapshot().reserved_cpu_cores == 1
    assert runtime.calls.count("start") == starts

    class Observer:
        def __init__(self, *args, **kwargs):
            pass

        def observe(self):
            return None

        def stop(self):
            return True  # Offline injected identity/absence attestation, not Docker proof.

    grant = next(a for a in execution.approvals if a.action == IntegrationAction.TERMINATE)
    result = recovered.reconcile_runtime(
        execution.context.run_id, termination_approval=grant, recovery_factory=Observer
    )
    assert result.state == "STOPPED"
    assert not recovered.host.resource_snapshot().reservations
    assert runtime.calls.count("start") == starts
    recovered.close()


def test_real_checkpoint_read_only_cli_and_no_implicit_upgrade(integrated, capsys):
    from adaptive_agent_harness.cli import main

    platform, execution, record, runtime, _ = integrated
    platform.submit(execution)
    path = platform.store.path
    platform.close()
    platform.store.close()
    before = path.read_bytes()
    assert (
        main(["harness", "inspect", str(record.context.harness_id), "--db", str(path), "--json"])
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output["scope"] == "RECORDED_REAL_PLATFORM_CHECKPOINT"
    assert output["data"]["execution_evidence"] == "STATIC"
    assert output["data"]["liveness"] == "UNKNOWN"
    assert path.read_bytes() == before
    assert not runtime.calls


def test_two_harness_fifo_predecessor_is_not_implicitly_started(integrated):
    platform, execution, _, runtime, availability = integrated
    platform.submit(execution)
    with pytest.raises(ValueError, match="FIFO_PREDECESSOR_PENDING"):
        platform.dispatch_next(availability=availability, expected_run_id=uuid4())
    assert not runtime.calls


def test_environment_and_connection_context_tamper_blocks(integrated):
    platform, execution, _, runtime, _ = integrated
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="FINGERPRINT_MISMATCH"):
        record = platform.store.load().registrations[0]
        type(record).model_validate(
            {
                **record.model_dump(),
                "context": record.context.model_copy(
                    update={"environment_manifest_sha256": "a" * 64}
                ),
            }
        )
    assert not runtime.calls


def test_runtime_bound_reports_ack_loss_and_reservations(integrated):
    from collections import deque

    from adaptive_agent_harness.contracts.reporting import (
        ReportCollectionPolicy,
        ReportSourceIdentity,
    )
    from adaptive_agent_harness.contracts.security_report import (
        SecurityReport,
        SOCBinding,
        SOCObservation,
    )

    platform, execution, record, runtime, availability = integrated
    platform.submit(execution)
    platform.dispatch_next(availability=availability)

    class Clock:
        value = datetime.now(UTC)

        def now(self):
            return self.value

    clock = Clock()
    platform.collector.clock = clock
    platform.transport._clock = clock
    binding = SOCBinding(
        agent_id=record.context.agent_id,
        harness_id=record.context.harness_id,
        run_id=execution.context.run_id,
        request_id=platform._runs[execution.context.run_id].queue_request.request_id,
        agent_source_sha256=record.context.source_sha256,
        soc_revision="e" * 40,
        execution_evidence="MEASURED",
    )
    identity = ReportSourceIdentity(
        source_id=uuid4(), binding=binding, transport_evidence="LOCAL_UNAUTHENTICATED"
    )

    class Provider:
        # Contract fixture only. Not evidence of an actual SOC observation.
        read_only = True

        def observe(self):
            return SOCObservation(
                runtime_state="RUNNING",
                report=SecurityReport(
                    report_id=uuid4(),
                    agent_id=binding.agent_id,
                    harness_id=binding.harness_id,
                    binding=binding,
                    generated_at=clock.now(),
                    reporting_period_start=clock.now(),
                    reporting_period_end=clock.now(),
                    execution_evidence="MEASURED",
                ),
            )

    platform.register_report_source(
        identity, Provider(), ReportCollectionPolicy(interval_seconds=1)
    )
    platform.transport._faults = deque(("DROP_ACK",))
    clock.value += timedelta(seconds=1)
    platform.tick_reports()
    saved = platform.store.load()
    assert saved.schedules[0].pending is not None
    assert len(saved.reports.reports) == 1
    assert saved.reports.sources[0].identity.transport_evidence == "LOCAL_UNAUTHENTICATED"
    clock.value += timedelta(seconds=5)
    platform.tick_reports()
    saved = platform.store.load()
    assert saved.schedules[0].pending is None
    assert len(saved.reports.reports) == 1
    assert platform.host.resource_snapshot().reserved_cpu_cores == 1
    assert (
        platform.management_view().harness_status(record.context.harness_id)["current_risk"]
        == "UNKNOWN"
    )
    runtime.exited.set()
    assert platform._handles[execution.context.run_id]._done.wait(3)
    platform.poll(execution.context.run_id)


def test_baseline_receipt_modification_blocks_optimization(integrated):
    platform, execution, _, runtime, availability = integrated
    runtime.exited.set()
    platform.submit(execution)
    platform.dispatch_next(availability=availability)
    assert platform._handles[execution.context.run_id]._done.wait(3)
    platform.poll(execution.context.run_id)
    (result,) = platform.baseline_results((execution.context.run_id,))
    assert result.runtime.run_id == execution.context.run_id
    path = Path(platform._runs[execution.context.run_id].receipt_path)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="BASELINE_RECEIPT_CHANGED"):
        platform.baseline_results((execution.context.run_id,))


def test_prepared_execution_review_never_grants_permission(integrated):
    from adaptive_agent_harness.porting.execution_review import prepare_execution_review

    platform, execution, record, runtime, _ = integrated
    draft = prepare_execution_review(
        record,
        execution.baseline_plan,
        output_directory=Path(execution.output_directory),
        docker_sha256=execution.runtime_approval.docker_sha256,
        base_image_id=execution.runtime_approval.base_image_id,
        allow_shared_user_namespace=True,
    )
    assert {g.status for g in draft.approvals} == {"REQUESTED"}
    with pytest.raises(ValueError, match="APPROVAL_NOT_GRANTED"):
        platform.submit(draft)
    assert not runtime.calls


def test_existing_incubation_engine_uses_host_receipts_and_keeps_baseline(
    integrated, tmp_path, monkeypatch
):
    """Full existing engine wiring with injected runtime, not optimization evidence."""
    import time
    from types import SimpleNamespace

    from adaptive_agent_harness.contracts.adaptation import (
        AdaptationBudget,
        ApprovedCandidateRequest,
        CandidateAuthorization,
        ConfigurationPatch,
    )
    from adaptive_agent_harness.contracts.integration import OnboardedAgent
    from adaptive_agent_harness.contracts.optimization import BottleneckFinding, ExperimentBudget
    from adaptive_agent_harness.harness import ContainerHarnessBuilder
    from adaptive_agent_harness.optimizer.planner import CandidatePlanner, HypothesisGenerator
    from adaptive_agent_harness.orchestration import host_runner
    from adaptive_agent_harness.orchestration.host_runner import HostBaselineRunner
    from adaptive_agent_harness.porting.execution_review import (
        accept_reviewed_request,
        prepare_execution_review,
    )

    # This is injected-runtime wiring, not elapsed-time/production-budget evidence.
    # Real SQLite and host scheduling must not consume its synthetic run budget.
    clock = [0.0]

    def tick():
        clock[0] += 0.01
        return clock[0]

    monkeypatch.setattr(host_runner, "time", SimpleNamespace(monotonic=tick, sleep=time.sleep))
    platform, execution, record, runtime, availability = integrated
    runtime.exited.set()
    master = execution.baseline_plan.model_copy(update={"repetitions": 3})
    baseline_tickets = tuple(
        reticket(
            execution,
            plan=BaselinePlan.model_validate(
                {**master.model_dump(), "repetitions": 1, "measurement_repetition": index}
            ),
        )
        for index in range(1, 4)
    )
    baseline = HostBaselineRunner(
        platform, baseline_tickets, availability=lambda: availability
    ).run(
        Path(record.package_directory),
        approval=execution.runtime_approval.execution,
        agent=record.agent,
        host=record.host,
        target=record.target,
        plan=master,
    )
    finding = BottleneckFinding(
        kind="TIMEOUT",
        evidence_run_ids=(baseline[0].runtime.run_id,),
        possible_causes=("Explicit synthetic failure fixture only",),
        uncertainty="HIGH",
        additional_measurements=("Real executions required",),
    )
    hypothesis, _ = HypothesisGenerator().generate(
        baseline[0].benchmark, [finding], record.specification, baseline[0].plan
    )[0]
    planned = CandidatePlanner().plan(
        hypothesis,
        ConfigurationPatch(field="timeout_seconds", before=5, after=10),
        baseline=baseline[0].benchmark,
        baseline_run_ids=tuple(r.runtime.run_id for r in baseline),
        specification=record.specification,
        runtime_plan=baseline[0].plan,
        agent=record.agent,
        target=record.target,
        budget=ExperimentBudget(max_runs=4, max_total_seconds=60),
        warmups=0,
    )
    authorization = CandidateAuthorization(
        approved_by="offline fixture exact patch",
        plan_sha256=content_hash(planned.model_dump(mode="json")),
        baseline_approval_ids=tuple({r.approval.approval_id for r in baseline}),
        reviewed_candidate_unknowns=record.specification.unknowns,
    )
    candidate = platform.porting.materialize(
        planned,
        Path(record.package_directory),
        agent=record.agent,
        host=record.host,
        target=record.target,
        runtime_plan=baseline[0].plan,
        output_root=tmp_path,
    )
    manifest = ContainerHarnessBuilder().verify(candidate.directory)
    candidate_sha = hashlib.sha256((candidate.directory / "manifest.json").read_bytes()).hexdigest()
    derived = OnboardedAgent.model_validate(
        {
            **record.model_dump(),
            "context": record.context.model_copy(
                update={
                    "harness_id": candidate.specification.harness_id,
                    "harness_specification_sha256": manifest.specification_sha256,
                    "package_sha256": candidate_sha,
                }
            ),
            "specification": candidate.specification,
            "package_directory": str(candidate.directory),
        }
    )
    approval = ExecutionApproval(
        approval_id=authorization.approval_id,
        approved_by=authorization.approved_by,
        mode=authorization.mode,
        agent_source_sha256=record.context.source_sha256,
        source_bundle_sha256=manifest.source_bundle_sha256,
        specification_sha256=manifest.specification_sha256,
        manifest_sha256=candidate_sha,
        reviewed_unknowns=candidate.specification.unknowns,
    )
    tickets = []
    for index in range(1, 4):
        output = tmp_path / f"candidate-output-{index}"
        output.mkdir(mode=0o700)
        slot = baseline[0].plan.model_copy(
            update={"timeout_seconds": 10, "measurement_repetition": index}
        )
        draft = prepare_execution_review(
            derived,
            slot,
            output_directory=output,
            docker_sha256="c" * 64,
            base_image_id="sha256:" + "d" * 64,
            allow_shared_user_namespace=True,
            candidate_id=planned.candidate.candidate_id,
            execution_approval=approval,
        )
        tickets.append(
            accept_reviewed_request(
                draft, review_sha256="a" * 64, actor_reference="offline fixture only"
            )
        )
    experiments = tmp_path / "experiments"
    experiments.mkdir(mode=0o700)
    engine = platform.incubation_engine(
        tickets=tickets,
        packages={planned.candidate.candidate_id: candidate},
        experiment_directory=experiments,
        availability=lambda: availability,
    )
    report = engine.run(
        [ApprovedCandidateRequest(plan=planned, authorization=authorization)],
        baseline_package=Path(record.package_directory),
        baseline=baseline,
        agent=record.agent,
        host=record.host,
        target=record.target,
        output_root=tmp_path,
        budget=AdaptationBudget(max_candidates=1, max_runs=4, max_total_seconds=60),
    )
    assert len(report.outcomes) == 1
    assert len(report.outcomes[0].results) == 3, report.outcomes[0].reasons
    assert report.outcomes[0].status in ("REGRESSED", "INCONCLUSIVE")
    assert report.selected_candidate_id is None
    assert report.final_package_reference == record.package_directory
    assert not report.automatically_deployed
    state = platform.store.load()
    assert len(state.experiments) == 2 and len(state.runs) == 6
    assert all(r.receipt_sha256 for r in state.runs)
    assert not state.host.reservations


def test_multiple_harnesses_share_fifo_and_do_not_auto_dispatch(integrated, tmp_path):
    from adaptive_agent_harness.contracts.integration import OnboardedAgent
    from adaptive_agent_harness.harness import ContainerHarnessBuilder
    from adaptive_agent_harness.porting.execution_review import (
        accept_reviewed_request,
        prepare_execution_review,
    )

    platform, execution, record, runtime, availability = integrated
    spec = type(record.specification).model_validate(
        {
            **record.specification.model_dump(),
            "harness_id": uuid4(),
            "version": "second-registration",
        }
    )
    package = ContainerHarnessBuilder().build(
        spec, record.agent, record.target, record.host, output_root=tmp_path
    )
    second = OnboardedAgent.model_validate(
        {
            **record.model_dump(),
            "context": record.context.model_copy(
                update={
                    "workflow_id": uuid4(),
                    "harness_id": spec.harness_id,
                    "harness_specification_sha256": package.manifest.specification_sha256,
                    "package_sha256": hashlib.sha256(
                        (package.directory / "manifest.json").read_bytes()
                    ).hexdigest(),
                }
            ),
            "specification": spec,
            "package_directory": str(package.directory),
        }
    )
    platform.register(second)
    output = tmp_path / "second-output"
    output.mkdir(mode=0o700)
    ticket = accept_reviewed_request(
        prepare_execution_review(
            second,
            execution.baseline_plan,
            output_directory=output,
            docker_sha256="c" * 64,
            base_image_id="sha256:" + "d" * 64,
            allow_shared_user_namespace=True,
        ),
        review_sha256="a" * 64,
        actor_reference="unit fixture",
    )
    first_queue = platform.submit(execution)
    with pytest.raises(ValueError, match="RUNTIME_ADAPTER_ALREADY_BOUND"):
        platform.submit(ticket)
    second_runtime = InjectedRuntime()
    second_runtime.exited.set()
    platform._runtime_factory = lambda _: second_runtime
    second_queue = platform.submit(ticket)
    platform.dispatch_next(availability=availability, expected_run_id=execution.context.run_id)
    assert platform.host.status(first_queue).state == "RUNNING"
    assert platform.dispatch_next(availability=availability) is None
    assert platform.host.status(second_queue).state == "QUEUED"
    runtime.exited.set()
    assert platform._handles[execution.context.run_id]._done.wait(3)
    platform.poll(execution.context.run_id)
    assert platform.host.status(second_queue).state == "QUEUED"
    assert platform.dispatch_next(availability=availability).request.request_id == second_queue
    assert platform._handles[ticket.context.run_id]._done.wait(3)
    platform.poll(ticket.context.run_id)
    assert not platform.host.resource_snapshot().reservations
    assert len(platform.management_view().list_harnesses()) == 2


def test_receipt_hardlink_is_rejected(integrated, tmp_path):
    platform, execution, _, runtime, availability = integrated
    runtime.exited.set()
    platform.submit(execution)
    platform.dispatch_next(availability=availability)
    assert platform._handles[execution.context.run_id]._done.wait(3)
    path = Path(execution.output_directory) / f"{execution.context.run_id}.receipt.json"
    os.link(path, tmp_path / "receipt-alias")
    with pytest.raises(ValueError):
        platform.poll(execution.context.run_id)
    assert platform.host.resource_snapshot().reserved_cpu_cores == 1
    assert platform.store.load().runs[0].receipt_sha256 is None


def test_host_runner_budget_does_not_begin_a_partial_trial(integrated):
    from adaptive_agent_harness.orchestration.host_runner import HostBaselineRunner

    platform, execution, record, runtime, availability = integrated
    slot = execution.baseline_plan.model_copy(update={"measurement_repetition": 1})
    ticket = reticket(execution, plan=slot)
    runner = HostBaselineRunner(platform, (ticket,), availability=lambda: availability)
    assert (
        runner.run(
            Path(record.package_directory),
            approval=execution.runtime_approval.execution,
            agent=record.agent,
            host=record.host,
            target=record.target,
            plan=execution.baseline_plan,
            max_total_seconds=1e-12,
        )
        == ()
    )
    assert not runtime.calls
    assert not platform.store.load().runs


def test_real_payload_ack_recovery_does_not_retry_or_release(integrated):
    from collections import deque

    from adaptive_agent_harness.contracts.reporting import (
        ReportCollectionPolicy,
        ReportSourceIdentity,
    )
    from adaptive_agent_harness.contracts.security_report import (
        SecurityReport,
        SOCBinding,
        SOCObservation,
    )

    platform, execution, record, runtime, availability = integrated
    platform.submit(execution)
    platform.dispatch_next(availability=availability)

    class Clock:
        value = datetime.now(UTC)

        def now(self):
            return self.value

    clock = Clock()
    platform.collector.clock = clock
    platform.transport._clock = clock
    binding = SOCBinding(
        agent_id=record.context.agent_id,
        harness_id=record.context.harness_id,
        run_id=execution.context.run_id,
        request_id=platform._runs[execution.context.run_id].queue_request.request_id,
        agent_source_sha256=record.context.source_sha256,
        soc_revision="e" * 40,
        execution_evidence="MEASURED",
    )
    identity = ReportSourceIdentity(
        source_id=uuid4(), binding=binding, transport_evidence="LOCAL_UNAUTHENTICATED"
    )

    class Provider:
        read_only = True
        calls = 0

        def observe(self):
            self.calls += 1
            return SOCObservation(
                runtime_state="RUNNING",
                report=SecurityReport(
                    report_id=uuid4(),
                    agent_id=binding.agent_id,
                    harness_id=binding.harness_id,
                    binding=binding,
                    generated_at=clock.now(),
                    reporting_period_start=clock.now(),
                    reporting_period_end=clock.now(),
                    execution_evidence="MEASURED",
                ),
            )

    provider = Provider()  # Interface fixture only; no actual SOC/measurement evidence.
    platform.register_report_source(identity, provider, ReportCollectionPolicy(interval_seconds=1))
    platform.transport._faults = deque(("DROP_ACK",))
    clock.value += timedelta(seconds=1)
    platform.tick_reports()
    pending = platform.store.load().schedules[0].pending
    handle = platform._handles[execution.context.run_id]
    platform.close()
    runtime.exited.set()
    assert handle._done.wait(3)
    recovered = IntegratedHarnessPlatform.resume(platform.store, clock=clock)
    recovered.tick_reports()
    assert provider.calls == 1
    assert recovered.store.load().schedules[0].snapshot.state == "DELIVERY_UNKNOWN"
    outcome = recovered.reconcile_report_delivery(
        identity.source_id, expected_envelope_sha256=pending.digest
    )
    assert outcome.status == "ACK_RECORDED"
    assert outcome.execution_evidence == "LOCAL_UNAUTHENTICATED"
    assert not outcome.automatic_retry
    assert recovered.store.load().schedules[0].pending is None
    assert recovered.host.resource_snapshot().reserved_cpu_cores == 1
    assert recovered.host.list()[0].state == "UNKNOWN"
    with pytest.raises(ValueError, match="CONFIRMED_RUNTIME_REQUIRED"):
        recovered.resume_reports(
            identity.source_id, provider, expected_source_sha256=identity.fingerprint
        )
    assert provider.calls == 1
    assert recovered.host.resource_snapshot().reserved_cpu_cores == 1
    recovered.close()
