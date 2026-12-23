"""Synthetic Windows replies and virtual PSI clocks; no Windows/Agent execution."""

import re
import time
from pathlib import Path

import pytest

from adaptive_agent_harness.runtime.host_probe import (
    _cleanup_windows,
    probe_windows_memory,
    require_windows_memory,
)


def fake_run(*, fault=None, cleanup="ABSENT"):
    calls = []

    def run(program, executable, timeout):
        calls.append((program, timeout))
        if "Stop-Process" in program:
            return {
                "events": [{"data": {"state": cleanup}}],
                "returncode": 0,
                "linux_child_reaped": True,
                "timed_out": False,
            }
        identifier = re.search(r"\$probe='([^']+)'", program)[1]
        phases = ["BOOT", "ENTRY", "OS_START", "OS_END", "MEMORY"]
        if "PERF_START" in program:
            phases += ["PERF_START", "PERF_END", "PROCESS_LIST_START", "PROCESS_LIST_END"]
        phases += ["EXIT"]
        events = [
            {
                "phase": p,
                "probe_id": identifier,
                "received_monotonic": time.monotonic(),
                "utc": "2026-11-11T00:00:00Z",
                "elapsed": i / 100,
                "data": {},
            }
            for i, p in enumerate(phases)
        ]
        events[1]["data"] = {"pid": 1234, "start_ticks": "12345678"}
        next(e for e in events if e["phase"] == "MEMORY")["data"] = {
            "total_bytes": 16 * 2**30,
            "available_bytes": 5 * 2**30,
        }
        result = {
            "events": events,
            "returncode": 0,
            "timed_out": False,
            "linux_child_reaped": True,
            "spawn_seconds": 0.01,
            "elapsed_seconds": 0.3,
        }
        if fault == "timeout":
            result.update(events=events[:3], returncode=-9, timed_out=True, elapsed_seconds=20)
        elif fault == "late":
            result["elapsed_seconds"] = 20.2
        elif fault == "unavailable":
            result.update(events=[], returncode=None, error="missing PowerShell")
        elif fault == "nonce":
            events[0]["probe_id"] = "other"
        elif fault == "residual":
            result.update(returncode=None, linux_child_reaped=False)
        elif fault == "invalid":
            events[4]["data"]["available_bytes"] = -1
        elif fault == "partial":
            events.pop(2)
        return result

    return run, calls


def require(probe, *, age=1, boot=None):
    return require_windows_memory(
        probe,
        now_monotonic=probe.started_monotonic + age,
        maximum_age_seconds=10,
        boot_id=boot or probe.boot_id,
    )


@pytest.mark.parametrize("source", ["CIM_OS", "LEGACY_CIM_DIAGNOSTIC"])
def test_valid_source_provenance_and_no_implicit_fallback(source):
    run, calls = fake_run()
    result = probe_windows_memory(source=source, run=run)
    assert require(result)["available_bytes"] == 5 * 2**30
    assert result.source == source and len(calls) == 1
    assert result.cleanup["windows_process"] == "FOREGROUND_EXIT_ACK"
    assert not result.execution_authority


@pytest.mark.parametrize(
    "fault", ["timeout", "late", "unavailable", "nonce", "invalid", "partial", "residual"]
)
def test_failures_never_produce_usable_host_memory(fault):
    run, calls = fake_run(fault=fault, cleanup="UNKNOWN")
    result = probe_windows_memory(run=run)
    assert result.measurements is None
    with pytest.raises(ValueError, match="HOST_MEMORY_UNKNOWN"):
        require(result)
    assert sum("Win32_OperatingSystem" in cmd for cmd, _ in calls) == 1
    if fault in {"timeout", "late"}:
        assert result.status == "TIMEOUT"
    if fault == "residual":
        assert result.cleanup["windows_process"] == "UNKNOWN"


def test_stale_cache_and_different_boot_cannot_supply_memory():
    run, _ = fake_run()
    probe = probe_windows_memory(run=run)
    with pytest.raises(ValueError, match="STALE"):
        require(probe, age=11)
    with pytest.raises(ValueError, match="INVALID_CLOCK"):
        require(probe, boot="different-boot")
    with pytest.raises(ValueError, match="INVALID_CLOCK"):
        require(probe, age=-1)


@pytest.mark.parametrize(
    "state", ["ABSENT", "OWNED_PROCESS_STOPPED", "PID_REUSED_NOT_TOUCHED", "UNKNOWN"]
)
def test_timeout_cleanup_retains_first_failure_and_identity(state):
    run, calls = fake_run(fault="timeout", cleanup=state)
    result = probe_windows_memory(run=run)
    assert result.status == "TIMEOUT"
    assert result.cleanup["windows_process"] == state
    assert "StartTime.ToUniversalTime().Ticks" in calls[-1][0]
    assert "12345678" in calls[-1][0] and "1234" in calls[-1][0]
    with pytest.raises(ValueError, match="HOST_MEMORY_UNKNOWN"):
        require(result)


def test_cleanup_missing_identity_does_not_kill_by_name():
    run, calls = fake_run()
    assert _cleanup_windows(None, Path("fake.exe"), run)["windows_process"] == "UNKNOWN"
    assert not calls


def test_fresh_windows_sample_cannot_bypass_existing_io_stability():
    from tests.unit.test_wheel_resource_control import Clock, sample

    from adaptive_agent_harness.contracts.wheel_resources import PayloadResourcePolicy
    from adaptive_agent_harness.runtime.wheel_resources import PayloadResourceControl

    clock = Clock()
    run, _ = fake_run()
    probe = probe_windows_memory(run=run)

    def observe():
        row = sample()
        row["io_full_avg10"] = 3 if 8 <= clock.now < 12 else 0
        return row

    gate = PayloadResourceControl(
        PayloadResourcePolicy(maximum_readiness_wait_seconds=60),
        sample=observe,
        hard_check=clock.hard,
        deadline=1800,
        clock=clock,
        sleep=clock.sleep,
    )
    assert require(probe)
    assert gate.preflight()["preflight_verified"]
    assert clock.now == 22 and gate.files_started == 0


def test_stale_windows_sample_fails_closed_in_existing_hard_check():
    from tests.unit.test_wheel_resource_control import Clock, sample

    from adaptive_agent_harness.contracts.wheel_resources import PayloadResourcePolicy
    from adaptive_agent_harness.runtime.wheel_resources import PayloadResourceControl

    clock = Clock()
    run, _ = fake_run()
    probe = probe_windows_memory(run=run)
    gate = PayloadResourceControl(
        PayloadResourcePolicy(),
        sample=sample,
        hard_check=lambda: require(probe, age=clock.now + 6),
        deadline=1800,
        clock=clock,
        sleep=clock.sleep,
    )
    with pytest.raises(ValueError, match="HOST_MEMORY_UNKNOWN:STALE"):
        gate.preflight()
    assert gate.files_started == 0


@pytest.mark.parametrize("bad", ["missing", "reversed", "naive"])
def test_invalid_stage_timestamps_fail_closed(bad):
    original, _ = fake_run()

    def run(program, executable, timeout):
        result = original(program, executable, timeout)
        if "Win32_OperatingSystem" in program:
            if bad == "missing":
                del result["events"][2]["utc"]
            elif bad == "reversed":
                result["events"][3]["elapsed"] = -1
            else:
                result["events"][2]["utc"] = "2026-11-11T00:00:00"
        return result

    result = probe_windows_memory(run=run)
    with pytest.raises(ValueError, match="HOST_MEMORY_UNKNOWN"):
        require(result)


def test_nonfinite_now_does_not_accept_cache():
    run, _ = fake_run()
    result = probe_windows_memory(run=run)
    with pytest.raises(ValueError, match="INVALID_CLOCK"):
        require(result, age=float("nan"))


@pytest.mark.parametrize("timeout", [False, True])
def test_bounded_runner_reaps_its_child(monkeypatch, timeout):
    import json

    from adaptive_agent_harness.runtime import host_probe

    now = [0.0]

    class Child:
        returncode = None
        killed = False
        waited = False

        def __init__(self, command, **kwargs):
            assert isinstance(command, list)
            assert kwargs["start_new_session"] is True
            if not timeout:
                kwargs["stdout"].write((json.dumps({"phase": "EXIT"}) + "\n").encode())
                kwargs["stdout"].flush()
                self.returncode = 0

        def poll(self):
            return self.returncode

        def kill(self):
            self.killed = True
            self.returncode = -9

        def wait(self, timeout):
            self.waited = True
            return self.returncode

    children = []

    def spawn(*args, **kwargs):
        child = Child(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(host_probe.subprocess, "Popen", spawn)
    monkeypatch.setattr(host_probe.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        host_probe.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds)
    )
    result = host_probe._run("synthetic", Path("fake.exe"), 20)
    assert result["timed_out"] == timeout
    assert result["linux_child_reaped"] and children[0].waited
    assert children[0].killed == timeout
    if timeout:
        assert 20 <= result["elapsed_seconds"] < 20.1
    else:
        assert result["events"][0]["phase"] == "EXIT"
