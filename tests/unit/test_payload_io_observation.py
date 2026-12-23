"""Synthetic timing/state evidence; no real Payload, Agent, loader or container."""

import json
import os
from pathlib import Path

import pytest
from tests.unit.test_wheel_resource_control import Clock, sample
from tests.unit.test_wheel_runtime_materialization import bundle as bundle

from adaptive_agent_harness.porting.rootfs_io import PayloadIOWatch, RootfsIO
from adaptive_agent_harness.runtime.rootfs_observer import PrestartedObserver
from adaptive_agent_harness.runtime.wheel_resources import (
    PayloadResourceControl,
    PayloadResourcePolicy,
)


def setup_control(tmp_path, *, enabled=True):
    clock = Clock()
    coverage = []
    alive = [True]

    def cover(start, end):
        if not alive[0]:
            raise ValueError("ROOTFS_OBSERVER_EXIT")
        # Use the production coverage verifier over explicitly synthetic independent samples.
        observer = object.__new__(PrestartedObserver)
        observer.check = lambda: None
        observer.samples = [
            {"host": {"monotonic_seconds": start - 0.1 + i * 0.5}}
            for i in range(int((end - start) * 2) + 2)
        ]
        observer.require_coverage(start, end)
        coverage.append((start, end))

    resource = PayloadResourceControl(
        PayloadResourcePolicy(independent_io_observation=enabled),
        sample=sample,
        hard_check=clock.hard,
        deadline=1800,
        clock=clock,
        sleep=clock.sleep,
        io_coverage=cover if enabled else None,
    )
    resource.preflight()
    path = tmp_path / "io.jsonl"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    io = RootfsIO(fd, seed="a" * 64, clock=clock, control=resource)
    resource.io_state_sink = lambda state: io.emit(
        {"kind": "STATE", "state": state, "monotonic": clock()}
    )
    return clock, resource, io, path, alive, coverage


@pytest.mark.parametrize("delay", [1, 3.032, 8])
def test_delayed_fsync_uses_real_coverage_gate_not_worker_heartbeat(tmp_path, delay):
    clock, resource, io, path, _, coverage = setup_control(tmp_path)
    watch = PayloadIOWatch(path, "a" * 64, clock=clock)
    with io.span("File fsync", "fixture.py"):
        watch.check(clock(), {"state": "S"})
        assert watch.state == "IO_IN_PROGRESS"
        clock.sleep(delay)
        watch.check(clock(), {"state": "S"})
    watch.check(clock(), {"state": "R"})
    assert watch.state == "RUNNING" and resource.state == "RUNNING"
    assert bool(coverage) == (delay > 3)
    assert bool(resource.snapshot()["io_continuity"]) == (delay > 3)
    os.close(io.fd)


def test_default_worker_gap_remains_a_hard_failure(tmp_path):
    clock, resource, io, *_ = setup_control(tmp_path, enabled=False)
    with pytest.raises(ValueError, match="OBSERVATION_GAP"):
        with io.span("File fsync"):
            clock.sleep(3.4)
            resource.check()
    assert resource.state == "HALTED"
    os.close(io.fd)


@pytest.mark.parametrize(
    "fault", ["observer", "supervisor", "PSI", "OOM", "SIGTERM", "checkpoint", "audit"]
)
def test_failures_propagate_during_io_without_publication(tmp_path, fault):
    clock, resource, io, _, alive, _ = setup_control(tmp_path)
    operation = (
        "Checkpoint"
        if fault == "checkpoint"
        else "Audit Commit"
        if fault == "audit"
        else "File fsync"
    )
    with pytest.raises((ValueError, RuntimeError, KeyboardInterrupt)):
        with io.span(operation):
            clock.sleep(3.4)
            if fault == "observer":
                alive[0] = False
            elif fault == "supervisor":
                resource.hard_check = lambda: (_ for _ in ()).throw(ValueError("SUPERVISOR_LOST"))
            elif fault in {"PSI", "OOM"}:

                def bad_sample():
                    row = sample(21 if fault == "PSI" else 0)
                    if fault == "OOM":
                        row["host"]["oom_kill_count"] = 1
                    return row

                resource.sample = bad_sample
            elif fault == "SIGTERM":
                raise KeyboardInterrupt("synthetic protected signal")
            else:
                raise RuntimeError(fault + " failed")
    assert not resource.io_stack
    os.close(io.fd)


def test_long_io_cannot_renew_lease_with_nested_events(tmp_path):
    clock, resource, io, path, *_ = setup_control(tmp_path)
    watch = PayloadIOWatch(path, "a" * 64, clock=clock)
    with pytest.raises(TimeoutError, match="IO_OPERATION_DEADLINE"):
        with io.span("File fsync"):
            clock.sleep(20)
            with io.span("File Write"):
                clock.sleep(11)
                watch.check(clock(), {"state": "S"})
    assert watch.state == "HALTED"
    os.close(io.fd)


def test_stopped_worker_and_fake_heartbeat_never_count_as_progress(tmp_path):
    clock, _, io, path, *_ = setup_control(tmp_path)
    watch = PayloadIOWatch(path, "a" * 64, clock=clock)
    with io.span("File Write"):
        pass
    watch.check(clock(), {"state": "R"})
    with pytest.raises(ValueError, match="WORKER_STOPPED"):
        watch.check(clock(), {"state": "T"})
    watch = PayloadIOWatch(path, "a" * 64, clock=clock)
    watch.check(clock(), {"state": "R"})
    for _ in range(7):
        clock.sleep(0.5)
        io.emit({"kind": "STATE", "state": "RUNNING", "monotonic": clock()})
    with pytest.raises(ValueError, match="WORKER_UNRESPONSIVE"):
        watch.check(clock(), {"state": "R"})
    os.close(io.fd)


def test_checkpoint_state_and_pause_budget_are_bounded(tmp_path):
    clock, _, io, path, *_ = setup_control(tmp_path)
    watch = PayloadIOWatch(path, "a" * 64, clock=clock)
    with io.span("Checkpoint"):
        watch.check(clock(), {"state": "S"})
        assert watch.state == "CHECKPOINTING"
    io.emit({"kind": "STATE", "state": "PAUSED", "monotonic": clock()})
    watch.check(clock(), {"state": "S"})
    clock.sleep(61)
    io.emit({"kind": "STATE", "state": "PAUSED", "monotonic": clock()})
    with pytest.raises(TimeoutError, match="PAUSE_BUDGET"):
        watch.check(clock(), {"state": "S"})
    os.close(io.fd)


def test_tampered_journal_is_rejected(tmp_path):
    clock, _, io, path, *_ = setup_control(tmp_path)
    with io.span("File fsync"):
        pass
    os.close(io.fd)
    rows = path.read_text().splitlines()
    row = json.loads(rows[-1])
    row["payload"]["seconds"] = 99
    path.write_text("\n".join([*rows[:-1], json.dumps(row)]) + "\n")
    with pytest.raises(ValueError, match="JOURNAL_CHAIN"):
        PayloadIOWatch(path, "a" * 64, clock=clock).check(clock(), {"state": "R"})


@pytest.mark.parametrize("delay", [1, 3.382])
def test_tiny_materializer_wires_real_fsync_and_atomic_publication(
    bundle, tmp_path, monkeypatch, delay
):
    from adaptive_agent_harness.porting.vision_packaging import (
        materialize_wheel_runtime_payload,
        verify_wheel_runtime_payload,
    )
    from adaptive_agent_harness.porting.wheel_checkpoint import WheelPayloadRecovery

    output, plan, *_ = bundle
    clock, resource, unused_io, _, _, _ = setup_control(tmp_path)
    os.close(unused_io.fd)
    recovery = WheelPayloadRecovery(output, plan, resource_policy=resource.policy.model_dump())
    recovery.io_control = resource
    recovery.file_gate = lambda: resource.before_file(
        checkpoint=lambda: recovery.checkpoint(observe=lambda *_: resource._hard()),
        commit=lambda *_: None,
    )
    original = os.fsync
    injected = []

    def delayed(fd):
        original(fd)
        if (
            not injected
            and resource.io_stack
            and resource.io_stack[-1]["operation"] == "File fsync"
        ):
            injected.append(True)
            clock.sleep(delay)

    monkeypatch.setattr(os, "fsync", delayed)
    result = materialize_wheel_runtime_payload(
        output, plan, authorize=lambda _: True, observe=resource.observe, recovery=recovery
    )
    proof = verify_wheel_runtime_payload(output, plan, result, observe=lambda *_: None)
    assert injected and proof["files_verified"] == len(result["files"])
    assert resource.state == "RUNNING"
    assert bool(resource.io_evidence) == (delay > 3)
    recovery.close()


@pytest.mark.parametrize("stamps", [[0.0, 0.5, 4.0], [2.0, 2.5, 3.0]])
def test_independent_coverage_gap_or_missing_prefix_is_never_filled(stamps):
    observer = object.__new__(PrestartedObserver)
    observer.check = lambda: None
    observer.samples = [{"host": {"monotonic_seconds": x}} for x in stamps]
    with pytest.raises(ValueError, match="COVERAGE"):
        observer.require_coverage(0.5, 4.1)


@pytest.mark.parametrize("fault", ["missing", "stopped", "pid_reused"])
def test_supervisor_detects_observer_loss_without_waiting_for_worker_io(
    tmp_path, monkeypatch, fault
):
    from scripts import supervise_wheel_payload_materialization as supervisor

    expected = {"pid": 321, "uid": os.getuid(), "starttime": 99, "state": "R"}
    observed = dict(expected)
    if fault == "stopped":
        observed["state"] = "T"
    elif fault == "pid_reused":
        observed["starttime"] += 1

    def identity(*args, **kwargs):
        if fault == "missing":
            raise ProcessLookupError()
        return observed

    monkeypatch.setattr(supervisor, "identity", identity)
    with pytest.raises(ValueError, match="ROOTFS_OBSERVER_EXIT"):
        supervisor.require_observer_liveness(
            tmp_path, {"observer": {"identity": expected}}, "a" * 64, 100, 30
        )


def test_observer_shutdown_requires_real_restore_binding_and_finite_handoff(tmp_path):
    from scripts import supervise_wheel_payload_materialization as supervisor

    restored = {
        "separate_process": True,
        "result": {"verified": True},
        "cleanup": {"cleanup_verified": True},
    }
    proof = tmp_path / "independent-restore.json"
    proof.write_text(json.dumps(restored))
    marker = {
        "review_sha256": "a" * 64,
        "kind": "AFTER_INDEPENDENT_RESTORE_BEFORE_OBSERVER_SHUTDOWN",
        "restore_sha256": supervisor.sha(proof),
        "monotonic": 100,
    }
    (tmp_path / "observer-shutdown.json").write_text(json.dumps(marker))
    supervisor.require_observer_liveness(tmp_path, {}, "a" * 64, 105, 30)
    with pytest.raises(ValueError, match="SHUTDOWN_BINDING_OR_DEADLINE"):
        supervisor.require_observer_liveness(tmp_path, {}, "a" * 64, 131, 30)
    restored["result"]["verified"] = False
    proof.write_text(json.dumps(restored))
    with pytest.raises(ValueError, match="SHUTDOWN_BINDING_OR_DEADLINE"):
        supervisor.require_observer_liveness(tmp_path, {}, "a" * 64, 106, 30)


def test_only_verified_supervisor_handoff_can_cover_final_metadata_idle(tmp_path):
    clock, _, io, path, *_ = setup_control(tmp_path)
    with io.span("Checkpoint"):
        pass
    watch = PayloadIOWatch(path, "a" * 64, clock=clock)
    watch.check(clock(), {"state": "S"})
    clock.sleep(4)
    # The Supervisor validates the independent restore marker and its fixed
    # deadline before passing this flag; a Worker journal cannot set it.
    watch.check(clock(), {"state": "S"}, finalizing=True)
    assert watch.state == "CHECKPOINTING"
    with pytest.raises(ValueError, match="WORKER_UNRESPONSIVE"):
        watch.check(clock(), {"state": "S"})
    os.close(io.fd)


def test_new_option_keeps_journal_open_for_verify_audit_and_independent_restore(
    bundle, tmp_path, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    from scripts import prepare_wheel_payload_policy_review as prep
    from scripts import run_wheel_payload_materialization as runner
    from tests.unit.test_wheel_payload_policy import grant

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.porting.runtime_build_session import PersistentAttemptAudit
    from adaptive_agent_harness.porting.wheel_checkpoint import WheelPayloadRecovery
    from adaptive_agent_harness.runtime.vision_standalone import (
        WheelPayloadAuthority,
        WheelPayloadSessionPolicy,
    )
    from adaptive_agent_harness.runtime.wheel_payload import invoke_wheel_payload_tool

    _, source_plan, *_ = bundle
    prepared = prep.prepare(
        tmp_path / "review",
        source_plan=source_plan,
        synthetic=True,
        checkpoint_every=64,
        supervised=True,
        resource_aware=True,
        independent_io_observation=True,
    )
    path = tmp_path / "review/review-final/execution-approval-request.json"
    review, plan, content, _ = runner.validate(path, prepared["review_sha256"])
    scope = review["scope"]
    root = path.parent / "execution"
    root.mkdir(mode=0o700)
    now = datetime.now(UTC)
    authority = WheelPayloadAuthority(
        root / "authority.sqlite",
        WheelPayloadSessionPolicy(
            project_root=str(tmp_path),
            created_at=now,
            expires_at=now + timedelta(minutes=30),
            review_sha256=prepared["review_sha256"],
            scope_sha256=content_hash(scope),
            materialization_plan_sha256=plan["plan_sha256"],
            environment_sha256=plan["environment_sha256"],
        ),
        create=True,
    )
    audit = PersistentAttemptAudit(root / "audit.sqlite3")
    clock = Clock()
    resource = PayloadResourceControl(
        scope["resource_policy"],
        sample=sample,
        hard_check=clock.hard,
        clock=clock,
        sleep=clock.sleep,
        deadline=1800,
        io_coverage=lambda start, end: None,
    )
    recovery = WheelPayloadRecovery(
        root / "payload", plan, resource_policy=scope["resource_policy"]
    )
    grants = {
        k: grant(k, v, prepared["review_sha256"], scope["expires_at"])
        for k, v in review["approval_subjects"].items()
    }
    try:
        result = invoke_wheel_payload_tool(
            authority,
            plan,
            root / "payload",
            grants["PAYLOAD_TOOL"],
            content_contract=content,
            content_approval=grants["CONTENT_TOOL"],
            audit=audit,
            check=lambda: None,
            recovery=recovery,
            resource_control=resource,
        )
        assert not recovery.io_stream.closed
        with recovery.diagnostics.span("Independent Restore"):
            clock.sleep(3.5)
        assert resource.io_evidence and resource.state == "RUNNING"
        assert runner.load(Path(result["receipt"]))["audit_events"] == 3
        with recovery.diagnostics.span("Audit Commit"):
            audit.finish_storage()
    finally:
        authority.close()
        audit.finish_storage()
        recovery.close()
    assert recovery.io_stream.closed
