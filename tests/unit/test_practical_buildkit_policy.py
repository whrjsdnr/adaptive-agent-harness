"""Personal opt-in policy boundaries; no Docker, installs or host changes."""

import errno
import threading
import time

import pytest
from tests.unit.test_buildkit_watchdog import FakeJob, observation

from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BuildKitWatchdogPolicy,
    DevTestBuildKitWatchdogPolicy,
)
from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation, BuildPressureGuard
from adaptive_agent_harness.runtime.buildkit_watchdog import (
    LinuxBuildHostSampler,
    observe_owned_build,
    pressure_violation,
)

GIB = 1024**3


def sample(**kw):
    return observation(**({"oom_kill_count": 0} | kw))


def test_strict_defaults_and_exact_scope_remain_separate():
    strict = BuildKitWatchdogPolicy()
    assert strict.minimum_available_bytes == 4 * GIB
    assert strict.maximum_sample_gap_seconds == 1
    assert strict.observation_failures_allowed == 0 and strict.build_seconds == 300
    dev = DevTestBuildKitWatchdogPolicy()
    assert dev.execution_mode == "DEV_TEST" and dev.build_seconds == 600
    with pytest.raises(ValueError):
        BuildKitWatchdogPolicy.model_validate(dev.model_dump())
    with pytest.raises(ValueError):
        DevTestBuildKitWatchdogPolicy(execution_mode="PRODUCTION")
    with pytest.raises(ValueError):
        DevTestBuildKitWatchdogPolicy(critical_available_bytes=0)


def test_previous_284kib_shortfall_blocks_strict_but_passes_dev():
    s = sample(available_bytes=4 * GIB - 284 * 1024)
    assert pressure_violation(s, sample(), BuildKitWatchdogPolicy()) == "HOST_MEMORY_LOW"
    guard = BuildPressureGuard(DevTestBuildKitWatchdogPolicy())
    assert guard.evaluate(s, sample(), 0) is None
    assert guard.evaluate(s, sample(), 100) is None


def test_low_memory_must_persist_and_recovery_resets_timer():
    guard = BuildPressureGuard(DevTestBuildKitWatchdogPolicy())
    low = sample(available_bytes=2 * GIB - 1)
    assert guard.evaluate(low, sample(), 10) is None
    assert guard.evaluate(low, sample(), 12.99) is None
    assert guard.evaluate(sample(available_bytes=2 * GIB), sample(), 13) is None
    assert guard.evaluate(low, sample(), 20) is None
    assert guard.evaluate(low, sample(), 22.99) is None
    assert guard.evaluate(low, sample(), 23) == "HOST_MEMORY_LOW_SUSTAINED"


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"available_bytes": GIB - 1}, "HOST_MEMORY_CRITICAL"),
        ({"memory_some_avg10": 20.01}, "HOST_MEMORY_PRESSURE"),
        ({"memory_full_avg10": 10.01}, "HOST_MEMORY_PRESSURE"),
        ({"cpu_some_avg10": 80.01}, "HOST_CPU_PRESSURE"),
        ({"swap_used_bytes": 512 * 1024**2 + 1}, "HOST_SWAP_GROWTH"),
        ({"oom_kill_count": 1}, "HOST_OOM_DETECTED"),
        ({"oom_kill_count": None}, "HOST_OOM_EVIDENCE_MISSING"),
        ({"observer_starttime": 999, "available_bytes": 0}, "HOST_OBSERVATION_IDENTITY_CHANGED"),
        ({"disk_free_bytes": {"/disk": 8 * GIB - 1}}, "HOST_DISK_LOW"),
    ],
)
def test_dev_immediate_blockers(change, reason):
    guard = BuildPressureGuard(DevTestBuildKitWatchdogPolicy())
    assert guard.evaluate(sample(**change), sample(), 0) == reason


def test_cpu_busy_is_not_oom_and_oom_counter_reset_blocks():
    guard = BuildPressureGuard(DevTestBuildKitWatchdogPolicy())
    assert guard.evaluate(sample(cpu_busy_percent=100), sample(), 0) is None
    assert guard.evaluate(sample(), sample(oom_kill_count=1), 1) == "HOST_OOM_COUNTER_RESET"


def test_one_transient_read_error_requires_recovery_and_durable_audit():
    recovered = threading.Event()
    events = []
    calls = 0

    def reader():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError(errno.EIO, "fixture read")
        if calls >= 3:
            recovered.set()
        return sample(monotonic_seconds=time.monotonic())

    monitor = BuildObservation(reader, DevTestBuildKitWatchdogPolicy(), events.append)
    monitor.start()
    try:
        assert recovered.wait(2)
        assert monitor.poll() is None
    finally:
        result = monitor.finish(time.monotonic() + 2)
    assert result["verified"] and result["observation_recovery_confirmed"]
    assert len(result["observation_errors"]) == 1
    assert sum(e["kind"] == "TRANSIENT_OBSERVATION_ERROR" for e in events) == 1
    assert result["audit"]["drained"]


@pytest.mark.parametrize(
    "error", [PermissionError(errno.EACCES, "fixture"), ValueError("identity")]
)
def test_access_and_identity_errors_are_not_transient(error):
    def reader():
        raise error

    result = observe_owned_build(FakeJob(), reader, DevTestBuildKitWatchdogPolicy(), lambda _: None)
    assert not result["dispatched"] and result["status"] == "BLOCKED"
    assert not result["observation"]["observation_errors"]


def test_second_transient_error_cancels_owned_build():
    calls = 0

    def reader():
        nonlocal calls
        calls += 1
        if calls > 1:
            raise OSError(errno.EIO, "fixture")
        return sample(monotonic_seconds=time.monotonic())

    job = FakeJob()
    result = observe_owned_build(job, reader, DevTestBuildKitWatchdogPolicy(), lambda _: None)
    assert result["status"] == "BLOCKED" and job.cancels == 1
    assert result["first_failure"] == "OBSERVATION_FAILED:OSError"
    assert result["cleanup_verified"] and result["observation"]["audit"]["drained"]


def test_unrecovered_error_is_never_success():
    monitor = BuildObservation(sample, DevTestBuildKitWatchdogPolicy(), lambda _: None)
    monitor.start()
    assert monitor.ready.wait(1)
    monitor.awaiting_recovery = True
    result = monitor.finish(time.monotonic() + 1)
    assert not result["verified"]
    assert result["first_failure"] == "OBSERVATION_RECOVERY_UNCONFIRMED"


def test_audit_failure_still_blocks_dev_success():
    def sink(event):
        raise OSError("audit fixture")

    result = observe_owned_build(
        FakeJob(completed=True), sample, DevTestBuildKitWatchdogPolicy(), sink
    )
    assert result["status"] == "BLOCKED"
    assert not result["observation"]["audit"]["drained"]


def test_linux_oom_counter_is_observed_readonly(tmp_path):
    sampler = LinuxBuildHostSampler((tmp_path,), observe_oom=True)
    s = sampler.sample()
    assert s.oom_kill_count is not None and s.oom_kill_count >= 0
    assert "proc_vmstat" in s.timings_seconds


def test_dev_gap_still_blocks_after_three_seconds():
    class Alive:
        def is_alive(self):
            return True

    now = [2.9]
    monitor = BuildObservation(
        sample, DevTestBuildKitWatchdogPolicy(), lambda _: None, clock=lambda: now[0]
    )
    monitor.started = monitor.last_completed = 0
    monitor.thread = Alive()
    assert monitor.poll() is None
    now[0] = 3.01
    assert monitor.poll() == "HOST_OBSERVATION_GAP"


def test_critical_memory_cancellation_and_failed_cancel_remain_blocked():
    for ack in [True, False]:
        count = 0

        def reader():
            nonlocal count
            count += 1
            return sample(available_bytes=5 * GIB if count == 1 else GIB - 1)

        job = FakeJob(cancel_ack=ack)
        result = observe_owned_build(job, reader, DevTestBuildKitWatchdogPolicy(), lambda _: None)
        assert result["first_failure"] == "HOST_MEMORY_CRITICAL"
        assert job.cancels == 1 and result["status"] == "BLOCKED"
        assert result["cleanup_verified"] == ack
