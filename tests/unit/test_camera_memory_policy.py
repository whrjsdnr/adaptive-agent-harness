"""New Camera-only DEV_TEST policy fixtures; no Docker or simulation execution."""

import time

import pytest
from tests.unit.test_buildkit_observation import observation

from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeDirectABIWatchdogPolicy,
    BridgeGoalWatchdogPolicy,
    BuildKitWatchdogPolicy,
    CameraMemoryPolicy,
    DockerLoadMemoryPolicy,
)
from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation, BuildPressureGuard
from adaptive_agent_harness.runtime.oci_io import camera_memory_snapshot


def sample(t=0, **kw):
    return observation(**({"monotonic_seconds": t, "oom_kill_count": 0} | kw))


def guard():
    g = BuildPressureGuard(BridgeDirectABIWatchdogPolicy(), camera_policy=CameraMemoryPolicy())
    g.set_camera_active(True)
    return g


def test_transient_warning_and_recovery_keep_old_policy_immediate():
    g = guard()
    base = sample()
    assert g.evaluate(sample(memory_full_avg10=10.02), base, 0) is None
    assert g.load_warning == {"full_percent": 10.02, "seconds": 0, "samples": 1}
    assert g.evaluate(sample(0.5), base, 0.5) is None
    assert g.load_warning is None
    assert (
        BuildPressureGuard(BridgeDirectABIWatchdogPolicy()).evaluate(
            sample(memory_full_avg10=10.02), base, 0
        )
        == "HOST_MEMORY_PRESSURE"
    )


def test_sustained_requires_time_and_valid_consecutive_samples():
    g = guard()
    base = sample()
    for t in [0, 0.5, 1, 1.5, 2, 2.5]:
        assert g.evaluate(sample(t, memory_full_avg10=11), base, t) is None
    assert g.evaluate(sample(3, memory_full_avg10=11), base, 3) == "HOST_CAMERA_MEMORY_SUSTAINED"
    assert g.load_warning["samples"] == 7


def test_recovery_resets_consecutive_period_and_gap_is_not_recovery():
    g = guard()
    base = sample()
    assert g.evaluate(sample(memory_full_avg10=11), base, 0) is None
    assert g.evaluate(sample(1), base, 1) is None
    assert g.evaluate(sample(2, memory_full_avg10=11), base, 2) is None
    assert g.load_warning["samples"] == 1 and g.load_warning["seconds"] == 0
    assert g.evaluate(sample(4), base, 4) == "HOST_CAMERA_OBSERVATION_GAP"


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"memory_full_avg10": 20}, "HOST_CAMERA_MEMORY_EMERGENCY"),
        ({"memory_some_avg10": 20.01}, "HOST_MEMORY_PRESSURE"),
        ({"oom_kill_count": 1}, "HOST_OOM_DETECTED"),
        ({"available_bytes": 512 * 1024**2}, "HOST_MEMORY_CRITICAL"),
        ({"swap_used_bytes": 513 * 1024**2}, "HOST_SWAP_GROWTH"),
        ({"cpu_some_avg10": 81}, "HOST_CPU_PRESSURE"),
        ({"oom_kill_count": None}, "HOST_OOM_EVIDENCE_MISSING"),
    ],
)
def test_emergency_and_other_guards_never_wait_for_three_seconds(changes, reason):
    assert guard().evaluate(sample(**({"memory_full_avg10": 11} | changes)), sample(), 0) == reason


def test_low_ram_duration_is_not_masked():
    g = guard()
    base = sample()
    for t in [0, 1, 2]:
        assert g.evaluate(sample(t, available_bytes=1500 * 1024**2), base, t) is None
    assert (
        g.evaluate(sample(3, available_bytes=1500 * 1024**2), base, 3)
        == "HOST_MEMORY_LOW_SUSTAINED"
    )


def test_managed_other_modes_and_mixed_policies_are_rejected():
    for policy in (BuildKitWatchdogPolicy(), BridgeGoalWatchdogPolicy()):
        with pytest.raises(ValueError, match="CAMERA_ONLY"):
            BuildPressureGuard(policy, camera_policy=CameraMemoryPolicy())
    with pytest.raises(ValueError, match="REQUIRES_PERSONAL"):
        BuildPressureGuard(
            BridgeDirectABIWatchdogPolicy(),
            DockerLoadMemoryPolicy(),
            camera_policy=CameraMemoryPolicy(),
        )
    assert BuildKitWatchdogPolicy().maximum_memory_full_avg10 == 5
    assert BridgeDirectABIWatchdogPolicy().maximum_memory_full_avg10 == 10


def test_camera_warning_and_diagnostics_reach_existing_observer_audit():
    events = []
    o = BuildObservation(
        lambda: sample(time.monotonic(), memory_full_avg10=10.02),
        BridgeDirectABIWatchdogPolicy(),
        events.append,
        camera_memory_policy=CameraMemoryPolicy().model_dump(mode="json"),
        camera_diagnostics=lambda: {"host_meminfo_bytes": {"Cached": 42}},
    )
    o.pressure.set_camera_active(True)
    o.start()
    try:
        assert o.ready.wait(2)
    finally:
        result = o.finish(time.monotonic() + 3)
    assert result["first_failure"] is None
    assert result["audit"]["pending"] == 0
    assert events[0]["camera_memory_warning"]["full_percent"] == 10.02
    assert events[0]["camera_memory_diagnostics"]["host_meminfo_bytes"]["Cached"] == 42
    assert "load_memory_warning" not in events[0]


def test_readonly_diagnostics_distinguish_missing_data_and_host_cache(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text(
        "MemAvailable: 100 kB\nCached: 20 kB\nDirty: 1 kB\nWriteback: 0 kB\n"
    )
    (proc / "pressure").mkdir()
    (proc / "pressure/memory").write_text("full avg10=10.02 avg60=1 avg300=1 total=123\n")
    result = camera_memory_snapshot(proc, tmp_path / "cgroups")
    assert result["host_meminfo_bytes"]["Cached"] == 20480
    assert result["host_meminfo_bytes"]["Writeback"] == 0
    assert "total=123" in result["host_memory_pressure_raw"]
    assert result["daemons"]["processes"] == []
    (proc / "meminfo").unlink()
    assert "MemAvailable" not in camera_memory_snapshot(proc)["host_meminfo_bytes"]
