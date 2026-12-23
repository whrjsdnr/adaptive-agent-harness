"""Offline Load-only pressure, process visibility and completed artifact boundaries."""

import copy
import hashlib
import time

import pytest
from tests.unit.test_buildkit_watchdog import observation
from tests.unit.test_oci_archive_ranges import archive as archive_fixture
from tests.unit.test_oci_archive_ranges import verify

from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeGoalWatchdogPolicy,
    BuildKitWatchdogPolicy,
    DockerLoadMemoryPolicy,
)
from adaptive_agent_harness.porting.local_oci import (
    bridge_archive_metadata,
    pack_bridge_archive_ranges,
    verify_bridge_load_archive,
)
from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation, BuildPressureGuard
from adaptive_agent_harness.runtime.oci_io import (
    OCIIOControl,
    docker_load_memory_snapshot,
    load_daemon_continuity,
)


def sample(t=0, **kw):
    return observation(**({"monotonic_seconds": t, "oom_kill_count": 0} | kw))


def guard():
    g = BuildPressureGuard(BridgeGoalWatchdogPolicy(), DockerLoadMemoryPolicy())
    g.set_load_active(True)
    return g


def test_transient_warning_and_recovery_does_not_change_legacy_policy():
    baseline = sample()
    high = sample(memory_full_avg10=14.15, memory_some_avg10=14.15)
    g = guard()
    assert g.evaluate(high, baseline, 0) is None
    assert g.load_warning["samples"] == 1
    assert g.evaluate(sample(0.5), baseline, 0.5) is None
    assert g.load_warning is None
    assert (
        BuildPressureGuard(BridgeGoalWatchdogPolicy()).evaluate(high, baseline, 0)
        == "HOST_MEMORY_PRESSURE"
    )
    g.set_load_active(False)
    assert g.evaluate(high, baseline, 1) == "HOST_MEMORY_PRESSURE"


def test_sustained_pressure_stops_at_duration_not_single_sample():
    g = guard()
    for t in (0, 0.5, 1, 1.5, 2, 2.5):
        assert g.evaluate(sample(t, memory_full_avg10=14), sample(), t) is None
    assert g.evaluate(sample(3, memory_full_avg10=14), sample(), 3) == "HOST_LOAD_MEMORY_SUSTAINED"


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"oom_kill_count": 1}, "HOST_OOM_DETECTED"),
        ({"available_bytes": 512 * 1024**2}, "HOST_MEMORY_CRITICAL"),
        ({"swap_used_bytes": 513 * 1024**2}, "HOST_SWAP_GROWTH"),
        ({"memory_full_avg10": 20}, "HOST_LOAD_MEMORY_EMERGENCY"),
        ({"memory_some_avg10": 21}, "HOST_MEMORY_PRESSURE"),
        ({"disk_free_bytes": {"/disk": 1}}, "HOST_DISK_LOW"),
        ({"observer_pid": 99}, "HOST_OBSERVATION_IDENTITY_CHANGED"),
    ],
)
def test_other_protection_not_masked_by_warning(change, reason):
    assert (
        guard().evaluate(
            sample(
                memory_full_avg10=14,
                **{k: v for k, v in change.items() if k != "memory_full_avg10"},
            ).model_copy(update={"memory_full_avg10": change.get("memory_full_avg10", 14)}),
            sample(),
            0,
        )
        == reason
    )


def test_missing_oom_and_observation_gaps_fail_closed():
    assert (
        guard().evaluate(sample().model_copy(update={"oom_kill_count": None}), sample(), 0)
        == "HOST_OOM_EVIDENCE_MISSING"
    )
    g = guard()
    assert g.evaluate(sample(), sample(), 0) is None
    assert g.evaluate(sample(2), sample(), 2) == "HOST_LOAD_OBSERVATION_GAP"


def test_managed_cannot_consume_new_policy():
    with pytest.raises(ValueError, match="REQUIRES_PERSONAL"):
        BuildPressureGuard(BuildKitWatchdogPolicy(), DockerLoadMemoryPolicy())
    assert BuildKitWatchdogPolicy().maximum_memory_full_avg10 == 5
    assert BridgeGoalWatchdogPolicy().maximum_memory_full_avg10 == 10


def process_fixture(root, pid=10, name="dockerd"):
    p = root / str(pid)
    p.mkdir()
    (p / "comm").write_text(name + "\n")
    (p / "stat").write_text(str(pid) + " (dockerd) " + " ".join(["S"] + ["0"] * 18 + ["100"]))
    (p / "status").write_text("VmRSS:\t123 kB\nVmHWM:\t456 kB\nVmSwap:\t7 kB\n")
    (p / "cgroup").write_text("0::/daemon\n")
    (p / "io").write_text("read_bytes: 123\nwrite_bytes: 456\n")
    return p


def test_process_diagnostics_distinguish_rss_shared_group_and_unknowns(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    process_fixture(proc)
    process_fixture(proc, 11, "containerd")
    process_fixture(proc, 12, "unrelated-agent")
    group = tmp_path / "groups" / "daemon"
    group.mkdir(parents=True)
    (group / "memory.stat").write_text("anon 100\nfile 200\n")
    d = docker_load_memory_snapshot(proc, tmp_path / "groups")
    assert {p["comm"] for p in d["processes"]} == {"dockerd", "containerd"}
    assert d["processes"][0]["memory_bytes"]["VmRSS"] == 123 * 1024
    assert d["processes"][0]["cgroup_values"]["memory.stat"].splitlines() == [
        "anon 100",
        "file 200",
    ]
    assert d["processes"][0]["cgroup_values"]["memory.current"] is None
    assert d["WSL_host_total"] is None and not d["daemon_hard_limits_enforced"]


def test_daemon_exit_and_unreadable_proc_not_reported_healthy(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    p = process_fixture(proc)
    (p / "stat").unlink()
    d = docker_load_memory_snapshot(proc, tmp_path)
    assert not d["processes"] and d["errors"][0]["error"] == "FileNotFoundError"
    # No cached/fabricated RSS after exit.
    (p / "comm").unlink()
    assert not docker_load_memory_snapshot(proc, tmp_path)["processes"]


@pytest.mark.parametrize("change", ["exit", "restart", "unreadable"])
def test_daemon_continuity_stops_on_loss_without_touching_process(change):
    before = {"processes": [{"comm": "dockerd", "pid": 20, "starttime": "100"}]}
    after = copy.deepcopy(before)
    if change in {"exit", "unreadable"}:
        after["processes"] = []
    else:
        after["processes"][0]["starttime"] = "200"
    assert load_daemon_continuity(before, after) == "HOST_LOAD_DAEMON_IDENTITY_OR_OBSERVATION_LOST"
    assert load_daemon_continuity(before, before) is None


def test_observer_persists_warning_and_daemon_loss_then_drains():
    events = []
    seen = iter(
        [{"processes": [{"comm": "dockerd", "pid": 20, "starttime": "100"}]}, {"processes": []}]
    )
    o = BuildObservation(
        lambda: sample(time.monotonic(), memory_full_avg10=14),
        BridgeGoalWatchdogPolicy(),
        events.append,
        load_memory_policy=DockerLoadMemoryPolicy().model_dump(mode="json"),
        load_diagnostics=lambda: next(seen),
    )
    o.pressure.set_load_active(True)
    o.start()
    try:
        assert o.ready.wait(2)
        deadline = time.monotonic() + 2
        while not o.first_failure and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        result = o.finish(time.monotonic() + 3)
    assert result["first_failure"] == "HOST_LOAD_DAEMON_IDENTITY_OR_OBSERVATION_LOST"
    assert result["audit"]["drained"] and result["audit"]["pending"] == 0
    assert events[0]["load_memory_warning"]["full_percent"] == 14
    assert events[1]["load_diagnostics"]["processes"] == []


@pytest.fixture
def completed(tmp_path):
    a = archive_fixture.__wrapped__(tmp_path)
    source = verify(a)
    base = a[1]
    owner = "20000000-0000-4000-8000-000000000001"
    tag = "aah-ros-gz-bridge:reused"
    library = "/opt/ros/jazzy/opt/gz_transport_vendor/lib"
    metadata = bridge_archive_metadata(source, base, owner, tag, library)
    archive = tmp_path / "completed.tar"
    pack = pack_bridge_archive_ranges(
        source,
        metadata,
        archive,
        io_control=OCIIOControl(
            deadline=time.monotonic() + 30, observe=lambda: None, bytes_per_second=8 * 1024**2
        ),
    )
    return archive, pack, metadata, source, base, owner, tag, library


def test_completed_archive_reused_with_exact_config_and_no_output_copy(completed):
    a, pack, m, source, base, owner, tag, lib = completed
    before = a.read_bytes()
    proof = verify_bridge_load_archive(
        a, pack, m, source, base, owner, tag, lib, deadline=time.monotonic() + 30
    )
    assert proof["prepared_load_artifact"]
    assert proof["artifact_owner_run_id"] == owner
    assert proof["sha256"] == hashlib.sha256(before).hexdigest()
    assert proof["staged_layer_bytes"] == 0 and a.read_bytes() == before
    assert proof["configuration_origin"] == "REPAIRED_METADATA_NOT_ACCEPTED_ENGINE_IMAGE"


@pytest.mark.parametrize("change", ["digest", "layer", "owner", "tag", "partial"])
def test_reuse_rejects_digest_lineage_ownership_tag_and_partial(completed, change):
    a, pack, m, source, base, owner, tag, lib = copy.deepcopy(completed)
    if change == "digest":
        pack["archive_sha256"] = "0" * 64
    if change == "layer":
        m["layers"][0]["size"] += 1
    if change == "owner":
        owner = "20000000-0000-4000-8000-000000000002"
    if change == "tag":
        tag = "aah-ros-gz-bridge:collision"
    if change == "partial":
        a.write_bytes(a.read_bytes()[:100])
    with pytest.raises((ValueError, KeyError)):
        verify_bridge_load_archive(
            a, pack, m, source, base, owner, tag, lib, deadline=time.monotonic() + 30
        )
