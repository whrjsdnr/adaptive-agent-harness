"""Scoped policy requires a fifth exact grant; default/Managed pressure stays unchanged."""

import json
import os
import signal
from types import SimpleNamespace

import pytest
from scripts import prepare_wheel_payload_policy_review as prep
from scripts import run_wheel_payload_materialization as runner
from tests.unit.test_wheel_payload_policy import grant
from tests.unit.test_wheel_resource_control import Clock, sample
from tests.unit.test_wheel_runtime_materialization import bundle as bundle

from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeDirectABIWatchdogPolicy,
    BuildHostSample,
)
from adaptive_agent_harness.contracts.wheel_resources import PayloadResourcePolicy
from adaptive_agent_harness.runtime.payload_pressure_policy import (
    memory_policy_contract,
    pressure_guard_for_scope,
)
from adaptive_agent_harness.runtime.wheel_resources import PayloadResourceControl


def scoped_policy():
    return PayloadResourcePolicy(
        memory_profile="INERT_DEV_TEST_C20",
        hard_full_percent=20,
        pause_full_percent=10,
        sustained_full_pressure_seconds=15,
        maximum_readiness_wait_seconds=60,
    )


def scope(policy):
    s = {
        "protocol": runner.PROTOCOL,
        "maximum_attempts": 1,
        "maximum_seconds": 1800,
        "network": "none",
        "runtime_execution": False,
        "downloads": 0,
        "installations": 0,
        "host_policy": BridgeDirectABIWatchdogPolicy().model_dump(mode="json"),
        "resource_policy": policy.model_dump(),
        "environment_sha256": "a" * 64,
        "plan_sha256": "b" * 64,
        "session_id": "fixture",
        "output": "/private/inert/payload",
        "uid_gid": [os.getuid(), os.getgid()],
        "resources": {
            "address_space_bytes": 3 * 1024**3,
            "real_uid_task_limit": 128,
            "cpu_affinity": [0, 1],
        },
    }
    c = memory_policy_contract(s)
    if c is not None:
        s["memory_policy_contract"] = c
    return s


def host(full=0, *, at=1, oom=0, available=8 * 1024**3):
    return BuildHostSample(
        monotonic_seconds=at,
        available_bytes=available,
        swap_used_bytes=0,
        memory_some_avg10=full,
        memory_full_avg10=full,
        cpu_some_avg10=0,
        cpu_full_avg10=0,
        cpu_busy_percent=0,
        disk_free_bytes={"fixture": 32 * 1024**3},
        disk_io_sectors={},
        observer_pid=os.getpid(),
        observer_starttime=1,
        oom_kill_count=oom,
    )


def test_default_remains_ten_and_scoped_twenty_is_an_explicit_combination():
    base = BridgeDirectABIWatchdogPolicy()
    assert base.maximum_memory_full_avg10 == 10
    old = pressure_guard_for_scope(base, scope(PayloadResourcePolicy()))
    assert old.evaluate(host(15), host(), 1) == "HOST_MEMORY_PRESSURE"
    new = pressure_guard_for_scope(base, scope(scoped_policy()))
    assert new.evaluate(host(15), host(), 1) is None
    assert base.maximum_memory_full_avg10 == 10
    with pytest.raises(ValueError):
        PayloadResourcePolicy(hard_full_percent=20)
    s = scope(scoped_policy())
    s.pop("memory_policy_contract")
    with pytest.raises(ValueError, match="CONTRACT_CHANGED"):
        pressure_guard_for_scope(base, s)


@pytest.mark.parametrize("failure", ["emergency", "sustained", "oom", "ram", "scope"])
def test_independent_guard_preserves_hard_limits_and_scope(failure):
    base = BridgeDirectABIWatchdogPolicy()
    s = scope(scoped_policy())
    if failure == "scope":
        s["runtime_execution"] = True
        with pytest.raises(ValueError):
            pressure_guard_for_scope(base, s)
        return
    guard = pressure_guard_for_scope(base, s)
    baseline = host()
    if failure == "emergency":
        assert guard.evaluate(host(21), baseline, 1) is not None
    elif failure == "sustained":
        assert guard.evaluate(host(15), baseline, 1) is None
        assert guard.evaluate(host(15, at=16), baseline, 16) == "HOST_PAYLOAD_FULL_PSI_SUSTAINED"
    elif failure == "oom":
        assert "OOM" in guard.evaluate(host(5, oom=1), baseline, 1)
    else:
        assert guard.evaluate(host(5, available=512 * 1024**2), baseline, 1) is not None


def test_transient_pressure_resets_sustained_window():
    guard = pressure_guard_for_scope(BridgeDirectABIWatchdogPolicy(), scope(scoped_policy()))
    baseline = host()
    assert guard.evaluate(host(15), baseline, 1) is None
    assert guard.evaluate(host(2, at=10), baseline, 10) is None
    assert guard.evaluate(host(15, at=20), baseline, 20) is None
    assert guard.evaluate(host(15, at=34), baseline, 34) is None


@pytest.mark.parametrize("failure", ["normalizes", "sustained", "emergency", "timeout"])
def test_worker_waits_or_halts_with_same_outer_budget(failure):
    clock = Clock()

    def read():
        if failure == "normalizes":
            full = 15 if clock.now < 5 else 0
        elif failure == "emergency":
            full = 21
        else:
            full = 15
        return sample(full)

    g = PayloadResourceControl(
        scoped_policy(),
        sample=read,
        hard_check=clock.hard,
        deadline=3 if failure == "timeout" else 1800,
        clock=clock,
        sleep=clock.sleep,
    )
    if failure == "normalizes":
        assert g.preflight()["preflight_verified"] and clock.now == 15
    else:
        with pytest.raises((ValueError, TimeoutError)):
            g.preflight()
        assert g.state == "HALTED" and clock.now <= 15
    assert g.files_started == 0


def test_twenty_percent_policy_requires_exact_fifth_grant(bundle, tmp_path):
    _, plan, *_ = bundle
    result = prep.prepare(
        tmp_path / "c20",
        source_plan=plan,
        synthetic=True,
        checkpoint_every=64,
        supervised=True,
        resource_aware=True,
        readiness_wait_seconds=60,
        memory_profile="INERT_DEV_TEST_C20",
    )
    path = tmp_path / "c20/review-final/execution-approval-request.json"
    review = json.loads(path.read_text())
    assert "MEMORY_POLICY_TOOL" in review["approval_subjects"]
    auth = {
        "grants": [
            grant(k, v, result["review_sha256"], review["scope"]["expires_at"]).model_dump(
                mode="json"
            )
            for k, v in review["approval_subjects"].items()
        ]
    }
    assert len(runner.validate(path, result["review_sha256"], auth)[3]) == 5
    with pytest.raises(ValueError, match="EXACT_GRANTS"):
        runner.validate(path, result["review_sha256"], {"grants": auth["grants"][:4]})
    review["scope"]["memory_policy_contract"]["output"] = "/other"
    path.write_text(json.dumps(review))
    with pytest.raises(ValueError, match="CONTRACT_CHANGED"):
        runner.validate(path, runner.sha(path))


def test_failure_finalization_records_signal_without_aborting_durable_cleanup():
    guard = SimpleNamespace(external=SimpleNamespace(writer_interrupted=False))
    with runner.protected_signals(guard):
        runner.mark_payload_failure_finalizing(guard, guard.external)
        signal.raise_signal(signal.SIGTERM)
    assert guard.termination_events[0]["signal"] == signal.SIGTERM
    assert guard.payload_failure_finalizing and guard.external.writer_interrupted


@pytest.mark.rootfs_observer_fixture
@pytest.mark.parametrize("cooperative_io", [False, True])
def test_scoped_four_process_fixture_and_signal_during_failure_receipt(
    bundle, tmp_path, cooperative_io
):
    import subprocess
    import sys

    _, plan, *_ = bundle
    result = prep.prepare(
        tmp_path / "scoped-integration",
        source_plan=plan,
        synthetic=True,
        checkpoint_every=64,
        supervised=True,
        resource_aware=True,
        readiness_wait_seconds=60,
        memory_profile="INERT_DEV_TEST_C20",
        cooperative_io=cooperative_io,
    )
    path = tmp_path / "scoped-integration/review-final/execution-approval-request.json"
    review = json.loads(path.read_text())
    auth = {
        "grants": [
            grant(k, v, result["review_sha256"], review["scope"]["expires_at"]).model_dump(
                mode="json"
            )
            for k, v in review["approval_subjects"].items()
        ]
    }
    (path.parent / "authorization.json").write_text(json.dumps(auth))
    # A normal full toy placement exercises all four roles with the fifth grant.
    outcome = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.supervise_wheel_payload_materialization",
            "--review",
            str(path),
            "--sha256",
            result["review_sha256"],
            "--authorization",
            str(path.parent / "authorization.json"),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        start_new_session=True,
    )
    assert outcome.returncode == 0, outcome.stderr[-6000:]
    completed = json.loads((path.parent / "execution/completion.json").read_text())
    assert completed["independent_restore"]["result"]["files_verified"] == 5
    assert not completed["runtime_verified"]

    # A separate fresh toy session injects SIGTERM exactly in failure Receipt fsync.
    result = prep.prepare(tmp_path / "failure-signal", source_plan=plan, synthetic=True)
    path = tmp_path / "failure-signal/review-final/execution-approval-request.json"
    review = json.loads(path.read_text())
    auth = {
        "grants": [
            grant(k, v, result["review_sha256"], review["scope"]["expires_at"]).model_dump(
                mode="json"
            )
            for k, v in review["approval_subjects"].items()
        ]
    }
    (path.parent / "authorization.json").write_text(json.dumps(auth))
    program = r"""
import json,os,signal,sys
from pathlib import Path
from scripts.run_wheel_payload_materialization import execute
from adaptive_agent_harness.runtime import wheel_payload as tool
original=os.fsync
fired=False
def fsync(fd):
    global fired
    target=os.readlink('/proc/self/fd/'+str(fd))
    if target.endswith('.receipt.json') and not fired:
        fired=True
        signal.raise_signal(signal.SIGTERM)
    return original(fd)
os.fsync=fsync
def fail(*args,**kwargs):raise ValueError('SYNTHETIC_FIRST_FAILURE')
tool.materialize_wheel_runtime_payload=fail
p=Path(sys.argv[1])
try:execute(p,sys.argv[2],json.loads((p.parent/'authorization.json').read_text()))
except ValueError as e:
    assert str(e)=='SYNTHETIC_FIRST_FAILURE'
    assert fired
else:raise AssertionError('failure not propagated')
"""
    outcome = subprocess.run(
        [sys.executable, "-c", program, str(path), result["review_sha256"]],
        capture_output=True,
        text=True,
        timeout=60,
        start_new_session=True,
    )
    assert outcome.returncode == 0, outcome.stderr[-6000:]
    import sqlite3

    with sqlite3.connect(
        (path.parent / "execution/authority.sqlite").absolute().as_uri() + "?mode=ro", uri=True
    ) as db:
        events = [
            json.loads(row[0]) for row in db.execute("SELECT payload FROM events ORDER BY seq")
        ]
    assert [e["kind"] for e in events] == ["OPEN", "RESERVE", "RESULT", "HALT"]
    assert events[2]["accepted"] is False
    failure = json.loads((path.parent / "execution/failure.json").read_text())
    assert failure["reason"] == "SYNTHETIC_FIRST_FAILURE"
    assert failure["received_signals"][0]["signal"] == signal.SIGTERM
