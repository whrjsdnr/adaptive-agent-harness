"""Fault-injected coordination tests, not real Docker/process measurement evidence."""

import hashlib
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from uuid import uuid4

import pytest
from tests.unit.test_baseline_runner import FakeDocker

from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.managed_execution import (
    ManagedExecutionApproval,
    ManagedExecutionReceipt,
)
from adaptive_agent_harness.contracts.runtime import BaselinePlan, ExecutionApproval
from adaptive_agent_harness.contracts.scheduling import HostResourceAvailability
from adaptive_agent_harness.harness import ContainerHarnessBuilder, HarnessSpecificationGenerator
from adaptive_agent_harness.orchestration.environments import HostHarnessManager
from adaptive_agent_harness.orchestration.real_execution import ManagedBaselineHandle
from adaptive_agent_harness.runtime.docker import RuntimeFailure
from adaptive_agent_harness.storage.baseline import JsonResultStore


class ControlledDocker(FakeDocker):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.exited = Event()

    def wait(self, name, timeout):
        self.step("wait")
        if not self.exited.wait(2):
            raise RuntimeFailure("COMMAND_TIMEOUT", "fixture deadline")

    def stop(self, name):
        super().stop(name)
        self.exited.set()

    def inspect(self, name):
        result = super().inspect(name)
        if "start" in self.calls and not self.exited.is_set():
            result["State"].update(Running=True, Status="running", Pid=321)
        return result


@pytest.fixture
def managed(container_inputs, tmp_path):
    agent, target, host, _, request = container_inputs
    from adaptive_agent_harness.analyzer import CompatibilityEngine
    from adaptive_agent_harness.contracts import ResourceLimits, SecuritySettings

    # No execution happens: declarations exercise the plan/approval boundary only.
    request = request.model_copy(
        update={
            "resource_limits": ResourceLimits(cpu_cores=1, ram_bytes=128 * 1024**2),
            "security": SecuritySettings(
                user_id=10001,
                group_id=10001,
                pids_limit=16,
                read_only_rootfs_compatible=known(True, "test declaration"),
            ),
        }
    )
    spec = HarnessSpecificationGenerator().generate(
        agent, target, host, CompatibilityEngine().assess(agent, target), request
    )
    package = ContainerHarnessBuilder().build(spec, agent, target, host, output_root=tmp_path)
    plan = BaselinePlan(
        input_sha256="a" * 64, expected_stdout="ok\n", timeout_seconds=5, build_timeout_seconds=10
    )
    execution = ExecutionApproval(
        approval_id=uuid4(),
        approved_by="unit fixture only",
        mode="TRUSTED_LOCAL_TRIAL",
        agent_source_sha256=agent.source.content_sha256,
        source_bundle_sha256=package.manifest.source_bundle_sha256,
        specification_sha256=package.manifest.specification_sha256,
        manifest_sha256=hashlib.sha256(
            (package.directory / "manifest.json").read_bytes()
        ).hexdigest(),
        reviewed_unknowns=spec.unknowns,
    )
    permit = ManagedExecutionApproval(
        execution=execution,
        run_id=uuid4(),
        plan_sha256=content_hash(plan.model_dump(mode="json")),
        implementation_sha256="b" * 64,
        docker_sha256="c" * 64,
        base_image_id="sha256:" + "d" * 64,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        allow_shared_user_namespace=True,
    )
    output = tmp_path / "results"
    output.mkdir(mode=0o700)
    store = JsonResultStore(output)
    manager = HostHarnessManager(
        request.resource_limits,
        availability=HostResourceAvailability(
            cpu_cores=known(1.0, "pool"), ram_bytes=known(128 * 1024**2, "pool")
        ),
    )

    def make(runtime=None, **overrides):
        return ManagedBaselineHandle(
            **dict(
                package=package.directory,
                approval=permit,
                plan=plan,
                agent=agent,
                host=host,
                target=target,
                runtime=runtime or ControlledDocker(),
                store=store,
                manager=manager,
            )
            | overrides
        )

    return make, manager, store, permit


def launch(managed, runtime=None):
    make, manager, _, _ = managed
    handle = make(runtime)
    manager.submit(handle.request, handle)
    manager.dispatch_next()
    return handle, manager


def test_real_handle_requires_host_reservation(managed):
    with pytest.raises(KeyError):
        managed[0]().start()


def test_start_receipt_and_explicit_resource_release(managed):
    runtime = ControlledDocker()
    handle, manager = launch(managed, runtime)
    assert handle.health() == "RUNNING"
    assert manager.resource_snapshot().reserved_cpu_cores == 1
    assert handle.receipt() is None
    runtime.exited.set()
    assert handle._done.wait(30)
    assert manager.resource_snapshot().reserved_cpu_cores == 1
    receipt = handle.reconcile(manager)
    assert manager.status(handle.request.request_id).state == "COMPLETED"
    assert manager.resource_snapshot().reserved_cpu_cores == 0
    assert receipt.result.runtime.host_pid == 321
    assert receipt.result.runtime.termination_confirmed
    saved = managed[2].directory / f"{handle.request.run_id}.receipt.json"
    assert ManagedExecutionReceipt.model_validate_json(saved.read_bytes()) == receipt
    with pytest.raises(FileExistsError):
        managed[2].claim_execution(handle.request.run_id)


@pytest.mark.parametrize("exit_code,expected", [(7, "FAILED"), (137, "FAILED"), (0, "COMPLETED")])
def test_exit_semantics(managed, exit_code, expected):
    runtime = ControlledDocker(exit_code=exit_code)
    handle, manager = launch(managed, runtime)
    runtime.exited.set()
    assert handle._done.wait(30)
    handle.reconcile(manager)
    assert manager.status(handle.request.request_id).state == expected


def test_cancellation_confirms_cleanup_before_release(managed):
    handle, manager = launch(managed)
    assert manager.cancel(handle.request.request_id).state == "CANCELLED"
    assert handle._done.is_set()
    assert manager.resource_snapshot().reserved_cpu_cores == 0
    assert handle.receipt().result.runtime.cleanup_verified


def test_unconfirmed_cleanup_preserves_reservation(managed):
    runtime = ControlledDocker(failure="remove")
    handle, manager = launch(managed, runtime)
    runtime.exited.set()
    assert handle._done.wait(30)
    handle.reconcile(manager)
    assert manager.resource_snapshot().reserved_cpu_cores == 1
    assert manager.cancel(handle.request.request_id).state == "RUNNING"
    assert manager.list()[0].state == "UNKNOWN"


def test_result_store_failure_is_unknown(managed, monkeypatch):
    handle, manager = launch(managed)

    def fail(_):
        raise OSError("injected failure")

    monkeypatch.setattr(managed[2], "save_managed", fail)
    handle.runtime.exited.set()
    assert handle._done.wait(30)
    assert handle.reconcile(manager) is None
    assert handle.error_code == "EXECUTION_RECORD_FAILED"
    assert manager.list()[0].state == "UNKNOWN"
    assert manager.resource_snapshot().reserved_cpu_cores == 1


@pytest.mark.parametrize(
    "field,value", [("plan_sha256", "f" * 64), ("expires_at", datetime(2020, 1, 1, tzinfo=UTC))]
)
def test_approval_changes_block_before_runtime(managed, field, value):
    runtime = ControlledDocker()
    with pytest.raises(ValueError):
        managed[0](runtime, approval=managed[3].model_copy(update={field: value}))
    assert runtime.calls == []


def test_package_tampering_blocks_before_runtime(managed):
    make, _, _, _ = managed
    handle = make()
    (handle.package / "agent/app.py").write_text("# changed\n")
    with pytest.raises(ValueError):
        make()


def test_receipt_tampering_rejected(managed):
    handle, manager = launch(managed)
    handle.runtime.exited.set()
    assert handle._done.wait(30)
    raw = handle.receipt().model_dump(mode="json")
    raw["result"]["runtime"]["stdout"] = "forged"
    with pytest.raises(ValueError, match="BINDING"):
        ManagedExecutionReceipt.model_validate(raw)
    handle.reconcile(manager)


def test_directory_replacement_blocks_publication(managed):
    handle = managed[0]()
    directory = managed[2].directory
    directory.rename(directory.with_name("old"))
    directory.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="DIRECTORY_CHANGED"):
        managed[2].claim_execution(handle.request.run_id)


def test_symlink_result_directory_rejected(tmp_path):
    original = tmp_path / "private"
    original.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(original, target_is_directory=True)
    with pytest.raises(ValueError):
        JsonResultStore(alias).require_private_directory()


def test_approval_mismatch_between_adapter_and_handle(managed):
    runtime = ControlledDocker()
    runtime.approval = managed[3].model_copy(update={"run_id": uuid4()})
    with pytest.raises(ValueError, match="RUNTIME_APPROVAL"):
        managed[0](runtime)
    assert runtime.calls == []


def test_plan_budget_cannot_be_raised_by_updating_hash(managed):
    handle = managed[0]()
    plan = handle.plan.model_copy(update={"timeout_seconds": 61.0})
    permit = managed[3].model_copy(
        update={"plan_sha256": content_hash(plan.model_dump(mode="json"))}
    )
    with pytest.raises(ValueError, match="BUDGET"):
        managed[0](plan=plan, approval=permit)


def test_approval_expiry_revalidated_at_start(managed):
    handle = managed[0]()
    handle.approval = handle.approval.model_copy(
        update={"expires_at": datetime(2020, 1, 1, tzinfo=UTC)}
    )
    managed[1].submit(handle.request, handle)
    assert managed[1].dispatch_next().state == "FAILED"
    assert handle.runtime.calls == []
    assert managed[1].resource_snapshot().reserved_cpu_cores == 0


def test_duplicate_execution_intent_blocks_runtime(managed):
    handle = managed[0]()
    managed[2].claim_execution(handle.request.run_id)
    managed[1].submit(handle.request, handle)
    assert managed[1].dispatch_next().state == "FAILED"
    assert handle.runtime.calls == []
    assert managed[1].resource_snapshot().reserved_cpu_cores == 0


def test_running_container_without_exit_proof_never_releases(managed):
    class Uncertain(ControlledDocker):
        def inspect(self, name):
            result = super().inspect(name)
            if "start" in self.calls:
                result["State"].update(Running=True, Status="running")
            return result

    handle, manager = launch(managed, Uncertain())
    handle.runtime.exited.set()
    assert handle._done.wait(30)
    assert handle.receipt().result.runtime.termination_confirmed is False
    handle.reconcile(manager)
    assert manager.resource_snapshot().reserved_cpu_cores == 1
    assert manager.list()[0].state == "UNKNOWN"


def test_unknown_mark_cannot_mutate_guarded_manager(managed):
    handle, manager = launch(managed)

    def guard():
        raise ValueError("SESSION_BLOCKED")

    manager._persistence_guard = guard
    with pytest.raises(ValueError, match="SESSION_BLOCKED"):
        manager.mark_unknown(handle.request.run_id)
    manager._persistence_guard = None
    manager.cancel(handle.request.request_id)


@pytest.mark.parametrize(
    "change,code",
    [
        ("implementation", "IMPLEMENTATION_CHANGED"),
        ("docker", "DOCKER_TOOL_CHANGED"),
        ("cgroup", "CGROUP_V2_REQUIRED"),
        ("namespace", "USER_NAMESPACE_UNVERIFIED"),
    ],
)
def test_managed_adapter_preflight_fail_closed(managed, tmp_path, monkeypatch, change, code):
    from adaptive_agent_harness.runtime.docker import DockerCLI
    from adaptive_agent_harness.runtime.managed import ManagedDockerCLI

    tool = tmp_path / "docker"
    tool.write_bytes(b"inert tool fixture")
    permit = managed[3].model_copy(
        update={
            "implementation_sha256": "a" * 64,
            "docker_sha256": hashlib.sha256(tool.read_bytes()).hexdigest(),
        }
    )
    monkeypatch.setattr(
        "adaptive_agent_harness.runtime.managed.implementation_hash", lambda: "a" * 64
    )
    monkeypatch.setattr(DockerCLI, "preflight", lambda _: {"CgroupVersion": "2"})
    if change == "implementation":
        permit = permit.model_copy(update={"implementation_sha256": "f" * 64})
    elif change == "docker":
        tool.write_bytes(b"changed")
    elif change == "cgroup":
        monkeypatch.setattr(DockerCLI, "preflight", lambda _: {"CgroupVersion": "1"})
    else:
        permit = permit.model_copy(update={"allow_shared_user_namespace": False})
    with pytest.raises(RuntimeFailure) as exc:
        ManagedDockerCLI(permit, binary=str(tool)).preflight()
    assert exc.value.code == code


def test_runtime_record_rejects_unproven_termination(managed):
    from adaptive_agent_harness.contracts.runtime import RuntimeRecord

    permit = managed[3]
    with pytest.raises(ValueError, match="Termination requires"):
        RuntimeRecord(
            run_id=permit.run_id,
            approval_id=permit.execution.approval_id,
            harness_version="v1",
            source_bundle_sha256="a" * 64,
            manifest_sha256="b" * 64,
            termination_confirmed=True,
        )


def test_timeout_zero_exit_is_cancelled_not_completed(managed):
    class Timeout(ControlledDocker):
        def wait(self, name, timeout):
            raise RuntimeFailure("COMMAND_TIMEOUT", "injected timeout")

    handle, manager = launch(managed, Timeout())
    assert handle._done.wait(30)
    receipt = handle.reconcile(manager)
    assert receipt.result.runtime.exit_code.value == 0
    assert receipt.result.runtime.timed_out
    assert receipt.result.benchmark.functional_validation.status == "FAIL"
    assert (
        next(
            m.value for m in receipt.result.benchmark.metrics if m.name == "process_error_indicator"
        )
        == 1.0
    )
    assert manager.status(handle.request.request_id).state == "CANCELLED"
    assert manager.resource_snapshot().reserved_cpu_cores == 0


def test_build_instructions_cannot_add_run_even_with_matching_spec(managed):
    from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
    from adaptive_agent_harness.runtime.managed import ManagedDockerCLI

    handle = managed[0]()
    spec = ContainerHarnessSpecification.model_validate_json(
        (handle.package / "harness.yaml").read_bytes()
    )
    (handle.package / "Dockerfile").write_text(
        "FROM " + spec.image.reference + "\nRUN touch /unexpected\n"
    )
    with pytest.raises(RuntimeFailure) as exc:
        ManagedDockerCLI(managed[3]).build(handle.package, "fixture", spec, 10, False)
    assert exc.value.code == "UNSAFE_BUILD_INSTRUCTIONS"


def test_directory_permission_change_blocks_intent(managed):
    handle = managed[0]()
    managed[2].directory.chmod(0o755)
    with pytest.raises(ValueError, match="DIRECTORY_CHANGED"):
        managed[2].claim_execution(handle.request.run_id)


def test_no_authority_to_release_another_managers_resources(managed):
    handle = managed[0]()
    other = HostHarnessManager(managed[1].capacity)
    with pytest.raises(ValueError, match="MANAGER_BINDING"):
        handle.reconcile(other)


def test_cancel_during_build_never_starts_agent(managed):
    entered, proceed = Event(), Event()

    class SlowBuild(ControlledDocker):
        def build(self, *args):
            entered.set()
            assert proceed.wait(3)
            return super().build(*args)

    runtime = SlowBuild()
    handle = managed[0](runtime)
    manager = managed[1]
    manager.submit(handle.request, handle)
    dispatch = Thread(target=manager.dispatch_next)
    dispatch.start()
    assert entered.wait(2)
    manager.cancel(handle.request.request_id)
    assert manager.resource_snapshot().reserved_cpu_cores == 1
    proceed.set()
    dispatch.join(timeout=3)
    assert not dispatch.is_alive()
    assert "start" not in runtime.calls
    assert manager.resource_snapshot().reserved_cpu_cores == 0
