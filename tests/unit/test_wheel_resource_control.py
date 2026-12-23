"""Deterministic pressure injection and tiny synthetic Wheels; never real payload Live."""

import copy
import json
from collections import deque
from pathlib import Path

import pytest
from scripts import prepare_wheel_payload_policy_review as prep
from scripts import run_wheel_payload_materialization as runner
from tests.unit.test_wheel_runtime_materialization import bundle as bundle

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.vision_packaging import materialize_wheel_runtime_payload
from adaptive_agent_harness.porting.wheel_checkpoint import (
    WheelPayloadRecovery,
    inspect_resume_source,
    verify_payload_checkpoints,
)
from adaptive_agent_harness.runtime.wheel_resources import (
    PayloadResourceControl,
    PayloadResourcePolicy,
)


class Clock:
    def __init__(self):
        self.now = 0.0
        self.hard_checks = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def hard(self):
        self.hard_checks.append(self.now)


def sample(full=0):
    return {
        "host": {
            "memory_full_avg10": full,
            "memory_some_avg10": full,
            "available_bytes": 4 * 1024**3,
            "swap_used_bytes": 0,
            "oom_kill_count": 0,
            "disk_free_bytes": {"fixture": 12 * 1024**3},
        },
        "io_full_avg10": 0,
        "io_some_avg10": 0,
        "rss_bytes": 32 * 1024**2,
        "cgroup": {
            "memory.max": "max",
            "memory.current": "100",
            "pids.max": "128",
            "pids.current": "4",
            "cpu.max": "max 100000",
        },
    }


@pytest.fixture
def control():
    clock = Clock()
    inputs = deque([sample()])

    def read():
        return copy.deepcopy(inputs.popleft() if len(inputs) > 1 else inputs[0])

    gate = PayloadResourceControl(
        PayloadResourcePolicy(),
        sample=read,
        hard_check=clock.hard,
        deadline=1800,
        clock=clock,
        sleep=clock.sleep,
    )
    return gate, clock, inputs


def warm(control):
    gate, clock, inputs = control
    assert gate.preflight()["preflight_verified"]
    assert clock.now == 10 and len(gate.records) == 21
    clock.sleep(0.5)
    return gate, clock, inputs


def test_sustained_preflight_never_treats_one_healthy_sample_as_future_guarantee(control):
    gate, clock, inputs = control
    inputs.extend([sample(), sample(3)])
    with pytest.raises(ValueError, match="PREFLIGHT_NOT_HEALTHY"):
        gate.preflight()
    assert gate.state == "HALTED" and clock.now < 10
    assert not gate.preflight_verified


@pytest.mark.parametrize(
    "fault", ["full", "ram", "swap", "oom", "rss_unknown", "disk", "cgroup", "io"]
)
def test_preflight_and_runtime_fail_closed_without_extending_deadline(control, fault):
    gate, _, inputs = control
    bad = sample()
    if fault == "full":
        bad["host"]["memory_full_avg10"] = 10.01
    elif fault == "ram":
        bad["host"]["available_bytes"] = 2 * 1024**3
    elif fault == "swap":
        bad["host"]["swap_used_bytes"] = 513 * 1024**2
    elif fault == "oom":
        bad["host"]["oom_kill_count"] = 1
    elif fault == "rss_unknown":
        bad["rss_bytes"] = None
    elif fault == "disk":
        bad["host"]["disk_free_bytes"] = {"fixture": 1}
    elif fault == "cgroup":
        bad["cgroup"]["pids.current"] = "128"
    else:
        bad["io_full_avg10"] = 3
    inputs.extend([sample(), bad])
    with pytest.raises(ValueError):
        gate.preflight()
    assert gate.state == "HALTED" and gate.deadline == 1800


def test_pause_commits_checkpoint_before_audit_and_requires_sustained_recovery(control):
    gate, clock, inputs = warm(control)
    inputs.clear()
    inputs.extend([sample(6), sample(), sample(), sample(6), sample()])
    events = []
    gate.before_file(
        checkpoint=lambda: events.append("CHECKPOINT"), commit=lambda kind, _: events.append(kind)
    )
    assert events == ["CHECKPOINT", "PAYLOAD_PAUSED", "PAYLOAD_RESUMED"]
    assert gate.state == "RUNNING" and gate.total_pause >= 5
    assert gate.files_started == 1 and gate.deadline == 1800
    assert len(clock.hard_checks) > 30  # Independent protection continues during waits.


@pytest.mark.parametrize(
    "fault", ["hard", "checkpoint", "audit", "supervisor", "pause_timeout", "session_timeout"]
)
def test_pause_never_swallows_protection_or_persistence_failure(control, fault):
    gate, clock, inputs = warm(control)
    inputs.clear()
    inputs.extend([sample(6), sample(11) if fault == "hard" else sample(6)])

    def fail():
        raise ValueError("SYNTHETIC_" + fault)

    if fault == "supervisor":
        gate.hard_check = fail
    if fault == "session_timeout":
        gate.deadline = clock.now + 1
    with pytest.raises((ValueError, TimeoutError)):
        gate.before_file(
            checkpoint=fail if fault == "checkpoint" else lambda: None,
            commit=(lambda *_: fail()) if fault == "audit" else lambda *_: None,
        )
    assert gate.state == "HALTED" and gate.files_started == 0
    with pytest.raises(ValueError, match="NO_REACTIVATION"):
        gate.check()
    with pytest.raises(ValueError, match="NO_REACTIVATION"):
        gate.preflight()


def test_repeated_warning_cannot_reset_total_pause_budget(control):
    gate, clock, inputs = warm(control)
    for _ in range(50):
        inputs.clear()
        inputs.extend([sample(6), sample()])
        clock.sleep(0.5)
        try:
            gate.before_file(checkpoint=lambda: None, commit=lambda *_: None)
        except TimeoutError as exc:
            assert "PAUSE_BUDGET" in str(exc)
            break
    else:
        pytest.fail("Total pause budget was reset")
    assert gate.state == "HALTED" and gate.total_pause <= 120 and clock.now < 1800


def test_stalled_sampling_is_not_a_healthy_sample(control):
    gate, clock, _ = control

    def stalled():
        clock.sleep(3.1)
        return sample()

    gate.sample = stalled
    with pytest.raises(ValueError, match="SAMPLE_STALL"):
        gate.preflight()


def test_no_file_starts_without_preflight_and_policy_cannot_relax_hard_limit(control):
    gate, _, _ = control
    with pytest.raises(ValueError, match="PREFLIGHT_REQUIRED"):
        gate.before_file(checkpoint=lambda: None, commit=lambda *_: None)
    with pytest.raises(ValueError):
        PayloadResourcePolicy(hard_full_percent=11)
    with pytest.raises(ValueError):
        PayloadResourcePolicy(extends_session_budget=True)


def test_file_gate_runs_before_temp_and_checkpoint_failure_leaves_no_published_file(bundle):
    output, plan, *_ = bundle
    recovery = WheelPayloadRecovery(
        output, plan, resource_policy=PayloadResourcePolicy().model_dump()
    )

    def fail():
        raise ValueError("SYNTHETIC_GATE_FAILURE")

    recovery.file_gate = fail
    with pytest.raises(ValueError, match="GATE_FAILURE"):
        materialize_wheel_runtime_payload(
            output, plan, authorize=lambda _: True, observe=lambda *_: None, recovery=recovery
        )
    assert not list(output.rglob("*"))
    assert not list(recovery.directory.glob("pending-*"))


def test_warning_during_file_only_pauses_at_next_atomic_file_boundary(bundle, control):
    output, plan, *_ = bundle
    gate, clock, inputs = warm(control)
    recovery = WheelPayloadRecovery(output, plan, resource_policy=gate.policy.model_dump())
    events = []
    recovery.file_gate = lambda: gate.before_file(
        checkpoint=lambda: recovery.checkpoint(observe=lambda *_: gate._hard()),
        commit=lambda kind, _: events.append(
            (kind, recovery.rows, len(list(output.rglob("pending-*"))))
        ),
    )
    injected = False

    def observe(kind, _):
        nonlocal injected
        if kind == "MEMBER_READ_WRITE_HASH" and not injected:
            injected = True
            clock.sleep(0.5)
            inputs.clear()
            inputs.extend([sample(6), sample()])
        gate.check()

    receipt = materialize_wheel_runtime_payload(
        output, plan, authorize=lambda _: True, observe=observe, recovery=recovery
    )
    assert events[0] == ("PAYLOAD_PAUSED", 1, 0)
    assert receipt["recovery"]["completed_files"] == 5
    assert verify_payload_checkpoints(recovery.directory, plan)["durable_completed_files"] == 5


def test_resource_policy_changes_recovery_subject_and_validates_review_bundle(bundle, tmp_path):
    _, plan, *_ = bundle
    result = prep.prepare(
        tmp_path / "resource-review",
        source_plan=plan,
        synthetic=True,
        checkpoint_every=64,
        supervised=True,
        resource_aware=True,
    )
    path = tmp_path / "resource-review/review-final/execution-approval-request.json"
    review, _, _, _ = runner.validate(path, result["review_sha256"])
    assert review["scope"]["resource_policy"] == PayloadResourcePolicy().model_dump()
    assert review["scope"]["recovery"]["resource_policy"] == review["scope"]["resource_policy"]
    review["scope"]["resource_policy"]["hard_full_percent"] = 11
    path.write_text(json.dumps(review))
    with pytest.raises(ValueError):
        runner.validate(path, runner.sha(path))


def test_resume_verification_still_rejects_tampered_sha_with_resource_gate(bundle):
    old, plan, *_ = bundle
    materialize_wheel_runtime_payload(old, plan, authorize=lambda _: True, observe=lambda *_: None)
    contract = inspect_resume_source(old, plan, observe=lambda *_: None)
    contract["files"]["demo/__init__.py"]["sha256"] = "0" * 64
    contract["resume_sha256"] = content_hash(
        {k: v for k, v in contract.items() if k != "resume_sha256"}
    )
    destination = old.parent / "next"
    destination.mkdir(mode=0o700)
    recovery = WheelPayloadRecovery(
        destination / "payload",
        plan,
        resume=contract,
        resource_policy=PayloadResourcePolicy().model_dump(),
    )
    recovery.file_gate = lambda: None
    with pytest.raises(ValueError, match="RESUME_SOURCE_CHANGED"):
        materialize_wheel_runtime_payload(
            destination / "payload",
            plan,
            authorize=lambda _: True,
            observe=lambda *_: None,
            recovery=recovery,
        )


@pytest.mark.rootfs_observer_fixture
def test_resource_control_real_sqlite_audit_and_independent_restore(bundle, tmp_path):
    import subprocess
    import sys
    from datetime import UTC, datetime, timedelta

    from tests.unit.test_wheel_payload_policy import grant

    from adaptive_agent_harness.porting.runtime_build_session import PersistentAttemptAudit
    from adaptive_agent_harness.runtime.vision_standalone import (
        WheelPayloadAuthority,
        WheelPayloadSessionPolicy,
    )
    from adaptive_agent_harness.runtime.wheel_payload import invoke_wheel_payload_tool

    _, source_plan, *_ = bundle
    prepared = prep.prepare(
        tmp_path / "integrated",
        source_plan=source_plan,
        synthetic=True,
        checkpoint_every=64,
        supervised=True,
        resource_aware=True,
    )
    review_path = tmp_path / "integrated/review-final/execution-approval-request.json"
    review, plan, content, _ = runner.validate(review_path, prepared["review_sha256"])
    scope = review["scope"]
    root = review_path.parent / "execution"
    root.mkdir(mode=0o700)
    now = datetime.now(UTC)
    policy = WheelPayloadSessionPolicy(
        project_root=str(tmp_path),
        created_at=now,
        expires_at=now + timedelta(minutes=30),
        review_sha256=prepared["review_sha256"],
        scope_sha256=content_hash(scope),
        materialization_plan_sha256=plan["plan_sha256"],
        environment_sha256=plan["environment_sha256"],
    )
    authority = WheelPayloadAuthority(root / "authority.sqlite", policy, create=True)
    audit = PersistentAttemptAudit(root / "audit.sqlite3")
    clock = Clock()

    def hard():
        clock.sleep(0.05)

    resources = PayloadResourceControl(
        scope["resource_policy"],
        hard_check=hard,
        sample=lambda: sample(6 if 10.5 <= clock.now < 12.5 else 0),
        deadline=1800,
        clock=clock,
        sleep=clock.sleep,
    )
    recovery = WheelPayloadRecovery(
        root / "payload", plan, resource_policy=scope["resource_policy"]
    )
    grants = {
        key: grant(key, subject, prepared["review_sha256"], scope["expires_at"])
        for key, subject in review["approval_subjects"].items()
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
            resource_control=resources,
        )
    finally:
        authority.close()
        audit.finish_storage()
    receipt = runner.load(Path(result["receipt"]))
    assert receipt["audit_events"] == 5  # START, PREFLIGHT, PAUSED, RESUMED, VERIFIED.
    runner.save_once(root / "plan.json", plan)
    names = ["plan.json", "authority.sqlite", "audit.sqlite3", Path(result["receipt"]).name]
    runner.save_once(
        root / "stage-evidence.json",
        {
            "files": {name: runner.sha(root / name) for name in names},
            "tool_receipt": result["receipt"],
        },
    )
    restored = runner.restore(root)
    assert restored["audit"]["events"] == 5 and restored["files_verified"] == 5
    assert restored["read_only"] and not restored["guest_execution"]
    independent = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json,sys;from pathlib import Path;"
            "from scripts.run_wheel_payload_materialization import restore;"
            "print(json.dumps(restore(Path(sys.argv[1]))))",
            str(root),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert json.loads(independent.stdout)["audit"]["events"] == 5


def test_halted_source_checkpoint_and_session_evidence_are_both_pinned(bundle):
    from datetime import UTC, datetime, timedelta

    from adaptive_agent_harness.porting.wheel_checkpoint import (
        halted_source_evidence,
        verify_halted_source_evidence,
    )
    from adaptive_agent_harness.runtime.vision_standalone import (
        WheelPayloadAuthority,
        WheelPayloadSessionPolicy,
    )

    old, plan, *_ = bundle
    recovery = WheelPayloadRecovery(old, plan, checkpoint_every=2)
    materialize_wheel_runtime_payload(
        old, plan, authorize=lambda _: True, observe=lambda *_: None, recovery=recovery
    )
    parent = old.parent
    now = datetime.now(UTC)
    policy = WheelPayloadSessionPolicy(
        project_root=str(parent),
        created_at=now,
        expires_at=now + timedelta(minutes=30),
        review_sha256="a" * 64,
        scope_sha256="b" * 64,
        materialization_plan_sha256=plan["plan_sha256"],
        environment_sha256=plan["environment_sha256"],
    )
    authority = WheelPayloadAuthority(parent / "authority.sqlite", policy, create=True)
    authority._append({"kind": "HALT", "reason": "SYNTHETIC_HALTED_SOURCE"})
    authority.close()
    for name, data in [
        ("failure.json", {"status": "HALTED"}),
        ("plan.json", plan),
        ("session-policy.json", policy.model_dump(mode="json")),
        (
            "process-preflight.json",
            {
                "observer": {
                    "parent": {"pid": 2**30},
                    "identity": {"pid": 2**30 + 1},
                    "restorer": {"pid": 2**30 + 2},
                }
            },
        ),
    ]:
        runner.save_once(parent / name, data)
    proof = halted_source_evidence(old)
    assert proof["checkpoint_evidence"]["durable_completed_files"] == 5
    verify_halted_source_evidence(proof)
    ack = next(recovery.directory.glob("checkpoint-*.json"))
    ack.chmod(0o600)
    ack.write_text(ack.read_text() + " ")
    with pytest.raises(ValueError, match="SESSION_EVIDENCE_CHANGED"):
        verify_halted_source_evidence(proof)


@pytest.mark.rootfs_observer_fixture
def test_stopped_synthetic_worker_does_not_stop_supervisor_observation(tmp_path):
    import os
    import signal
    import sys
    import time

    from adaptive_agent_harness.runtime.buildx_session import observe_owned_process
    from adaptive_agent_harness.runtime.child_measurement import MeasuredChild

    observations = []
    state = {"stopped": None, "continued": False}
    with (tmp_path / "stdout").open("wb") as out, (tmp_path / "stderr").open("wb") as err:
        child = MeasuredChild(
            [sys.executable, "-c", "import time;time.sleep(0.4)"],
            cwd=Path.cwd(),
            env=dict(os.environ),
            stdout=out,
            stderr=err,
            start_new_session=True,
        )

        def observe():
            now = time.monotonic()
            observations.append(now)
            if state["stopped"] is None:
                os.kill(child.pid, signal.SIGSTOP)
                state["stopped"] = now
            elif not state["continued"] and now - state["stopped"] >= 0.3:
                os.kill(child.pid, signal.SIGCONT)
                state["continued"] = True

        result = observe_owned_process(
            child, deadline=time.monotonic() + 5, cleanup_seconds=1, observe=observe
        )
    assert result["cleanup_verified"] and child.returncode == 0
    assert sum(t <= state["stopped"] + 0.3 for t in observations) >= 3
    assert not Path(f"/proc/{child.pid}").exists()


@pytest.mark.parametrize("bad", ["missing_resume", "wrong_run_id"])
def test_audit_valid_chain_cannot_hide_invalid_pause_sequence(tmp_path, bad):
    from adaptive_agent_harness.porting.runtime_build_session import PersistentAttemptAudit
    from adaptive_agent_harness.runtime.wheel_payload import verify_payload_audit

    path = tmp_path / "audit.sqlite3"
    audit = PersistentAttemptAudit(path)
    kinds = ["PAYLOAD_START", "PAYLOAD_RESOURCE_PREFLIGHT", "PAYLOAD_PAUSED"]
    if bad != "missing_resume":
        kinds.append("PAYLOAD_RESUMED")
    kinds.append("PAYLOAD_VERIFIED")
    for kind in kinds:
        audit([{"kind": kind, "run_id": "other" if bad == "wrong_run_id" else "run"}])
    audit.finish_storage()
    with pytest.raises(ValueError, match="STATE_SEQUENCE"):
        verify_payload_audit(path, "run", len(kinds), resource_aware=True)


@pytest.mark.parametrize("attack", ["reparented", "pid_reused", "zombie", "stopped", "missing"])
def test_worker_supervisor_attestation_fails_closed(monkeypatch, attack):
    from adaptive_agent_harness.runtime import rootfs_observer
    from adaptive_agent_harness.runtime.wheel_resources import require_payload_supervisor

    expected = {"pid": 101, "starttime": 1000, "uid": 1000, "state": "R"}
    actual = dict(expected)
    if attack == "reparented":
        actual["pid"] = 1
    elif attack == "pid_reused":
        actual["starttime"] = 2000
    elif attack == "zombie":
        actual["state"] = "Z"
    elif attack == "stopped":
        actual["state"] = "T"

    def observed(*_, **__):
        if attack == "missing":
            raise ProcessLookupError("synthetic owner exit")
        return actual

    monkeypatch.setattr(rootfs_observer, "identity", observed)
    with pytest.raises(ValueError, match="SUPERVISOR_LOST"):
        require_payload_supervisor(expected)
