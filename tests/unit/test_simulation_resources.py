"""Personal simulation boundaries; no Docker, Gazebo, PX4 or DDS execution."""

import hashlib
import importlib.util
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.unit.test_buildkit_watchdog import observation
from tests.unit.test_px4_local_runtime_image import local_case as local_case
from tests.unit.test_px4_simulation import FakeSimulation
from tests.unit.test_px4_simulation import simulation_case as simulation_case

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import BuildKitWatchdogPolicy
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.px4_simulation import (
    PX4SimulationSession,
    SimulationResourcePolicy,
)
from adaptive_agent_harness.porting.runtime_build_session import verify_attempt_audit
from adaptive_agent_harness.runtime.buildkit_observation import BuildPressureGuard
from adaptive_agent_harness.runtime.px4_simulation import run_simulation, simulation_requests
from adaptive_agent_harness.runtime.simulation_resources import (
    SimulationStageGate,
    simulation_admission,
    workload_snapshot,
)

GIB = 1024**3


def sample(**changes):
    return observation(oom_kill_count=0, **changes)


def test_dev_opt_in_keeps_managed_strict_and_requires_policy():
    assert BuildKitWatchdogPolicy().minimum_available_bytes == 4 * GIB
    assert SimulationResourcePolicy().minimum_available_bytes == 2 * GIB
    with pytest.raises(ValueError):
        SimulationResourcePolicy(container_ram_bytes=2 * GIB)


@pytest.mark.parametrize(
    "available,status",
    [
        (4 * GIB - 284 * 1024, "READY_FOR_APPROVAL"),
        (3 * GIB, "READY_FOR_APPROVAL"),
        (2 * GIB, "READY_FOR_APPROVAL"),
        (2 * GIB - 1, "BLOCKED"),
        (GIB - 1, "BLOCKED"),
    ],
)
def test_admission_shared_host_not_hardware_equivalence(available, status):
    plan = simulation_admission(
        sample(available_bytes=available), SimulationResourcePolicy(), affinity={0, 1}
    )
    assert plan["status"] == status
    assert plan["simulator_ram_cap_bytes"] == 3 * GIB
    assert plan["agent_separate_ram_cap_bytes"] is None
    assert plan["measured_minimum_sitl_ram"] == "UNKNOWN"
    assert plan["smaller_profile"]["status"].startswith("NOT_EXECUTABLE")


def test_pending_reservations_unknown_and_affinity_block():
    p = SimulationResourcePolicy()
    assert (
        simulation_admission(sample(), p, held_ram_bytes=None, affinity={0, 1})["reason"]
        == "RESERVATIONS_UNVERIFIED"
    )
    assert (
        simulation_admission(
            sample(available_bytes=3 * GIB), p, held_ram_bytes=2 * GIB, affinity={0, 1}
        )["status"]
        == "BLOCKED"
    )
    assert (
        simulation_admission(sample(), p, affinity={2})["reason"]
        == "SIMULATION_AFFINITY_UNAVAILABLE"
    )


def test_transient_low_memory_waits_before_next_stage_and_recovers():
    rows = iter(
        [
            sample(available_bytes=3 * GIB, monotonic_seconds=0),
            sample(available_bytes=2 * GIB - 1, monotonic_seconds=0.5),
            sample(available_bytes=3 * GIB, monotonic_seconds=1),
        ]
    )
    gate = SimulationStageGate(lambda: next(rows), SimulationResourcePolicy())
    assert gate.check()
    assert not gate.check()
    assert gate.check()


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"available_bytes": GIB - 1}, "CRITICAL"),
        ({"memory_some_avg10": 21}, "PRESSURE"),
        ({"memory_full_avg10": 11}, "PRESSURE"),
        ({"swap_used_bytes": 512 * 1024**2 + 1}, "SWAP"),
        ({"oom_kill_count": 1}, "OOM"),
        ({"observer_starttime": 11}, "IDENTITY"),
    ],
)
def test_runtime_violations_remain_fail_closed(changes, reason):
    guard = BuildPressureGuard(SimulationResourcePolicy())
    baseline = sample()
    changed = baseline.model_copy(update=changes)
    assert reason in guard.evaluate(changed, baseline, 1)


def test_sustained_memory_and_observation_gap():
    guard = BuildPressureGuard(SimulationResourcePolicy())
    baseline = sample()
    low = sample(available_bytes=2 * GIB - 1)
    assert guard.evaluate(low, baseline, 1) is None
    assert guard.evaluate(low, baseline, 3.99) is None
    assert guard.evaluate(low, baseline, 4) == "HOST_MEMORY_LOW_SUSTAINED"
    rows = iter([sample(monotonic_seconds=0), sample(monotonic_seconds=3.01)])
    gate = SimulationStageGate(lambda: next(rows), SimulationResourcePolicy())
    assert gate.check()
    with pytest.raises(RuntimeError, match="OBSERVATION_GAP"):
        gate.check()


def balanced(scope):
    policy = SimulationResourcePolicy()
    raw = json.dumps(policy.model_dump(mode="json"), sort_keys=True).encode()
    (Path(scope.support_root) / "simulation-resource-policy.json").write_bytes(raw)
    hashes = {
        **scope.support_sha256,
        "simulation-resource-policy.json": hashlib.sha256(raw).hexdigest(),
    }
    spec = scope.specification.model_copy(
        update={
            "support_files": hashes,
            "argv": (
                *scope.specification.argv,
                "--resource-policy",
                "/opt/harness/simulation-resource-policy.json",
            ),
        }
    )
    return PX4SimulationSession.model_validate(
        {
            **scope.model_dump(),
            "resource_policy": policy,
            "minimum_available_bytes": 2 * GIB,
            "specification": spec,
            "support_sha256": hashes,
        }
    )


@pytest.mark.parametrize("fault", [None, "oom", "observation", "audit", "cleanup"])
def test_balanced_host_observer_gates_acceptance_and_drains(simulation_case, monkeypatch, fault):
    scope, image, _, store = simulation_case
    with pytest.raises(ValueError, match="STRICT"):
        PX4SimulationSession.model_validate(
            {**scope.model_dump(), "minimum_available_bytes": 2 * GIB}
        )
    scope = balanced(scope)
    request, cleanup = simulation_requests(scope)
    grants = {
        key: IntegrationApproval(
            action=action,
            subject_sha256=content_hash(subject),
            approved_by="Mock",
            status="APPROVED",
            review_sha256="f" * 64,
            expires_at=scope.expires_at,
        )
        for key, action, subject in [
            ("session_approval", IntegrationAction.SESSION_OPEN, scope.model_dump(mode="json")),
            ("execute_approval", IntegrationAction.EXECUTE, request),
            ("cleanup_approval", IntegrationAction.TERMINATE, cleanup),
        ]
    }

    def take():
        if fault == "observation":
            raise OSError("fixture")
        return sample(monotonic_seconds=time.monotonic(), available_bytes=3 * GIB)

    monkeypatch.setattr(
        "adaptive_agent_harness.runtime.px4_simulation.LinuxBuildHostSampler",
        lambda *a, **kw: SimpleNamespace(sample=take),
    )
    monkeypatch.setattr(
        "adaptive_agent_harness.runtime.px4_simulation.workload_snapshot",
        lambda _: {"docker_error": None},
    )
    if fault == "audit":

        def fail(*_):
            raise OSError("audit fixture")

        monkeypatch.setattr(
            "adaptive_agent_harness.runtime.px4_simulation.append_attempt_audit", fail
        )
        monkeypatch.setattr(
            "adaptive_agent_harness.runtime.px4_simulation.append_attempt_audit_batch", fail
        )
    runtime = FakeSimulation(scope, image, fault)
    receipt = run_simulation(scope, store=store, runtime=runtime, **grants)
    assert receipt["status"] == ("LIVE_VALIDATED" if fault is None else "BLOCKED")
    assert receipt["host_observation"]["observer_stopped"]
    if fault not in ("audit", "observation"):
        audit = receipt["host_observation"]["audit"]
        assert audit["drained"] and audit["enqueued"] == audit["committed"]
        assert verify_attempt_audit(
            Path(scope.execution_root) / "resource-audit.sqlite3", audit["committed"]
        )["chain_verified"]


def load_supervisor():
    spec = importlib.util.spec_from_file_location(
        "resource_supervisor", Path(__file__).parents[1] / "fixtures/px4_simulation/supervisor.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_guest_pressure_blocks_first_process_and_cleanup_is_preserved(tmp_path, monkeypatch):
    module = load_supervisor()

    def block():
        raise RuntimeError("HOST_MEMORY_CRITICAL")

    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: pytest.fail("must not start"))
    result = module.run(
        {"timeout_seconds": 150, "cleanup_seconds": 5},
        "a" * 64,
        work=tmp_path,
        resource_gate=SimpleNamespace(check=block, rows=[]),
    )
    assert result["first_failure"]["reason"] == "HOST_MEMORY_CRITICAL"
    assert result["cleanup"] == []


def test_guest_stage_crash_prevents_later_stage(tmp_path, monkeypatch):
    module = load_supervisor()
    starts = []
    monkeypatch.setattr(module, "commands", lambda _: [("px4", ["fake"]), ("dds", ["fake"])])
    monkeypatch.setattr(
        module.subprocess,
        "Popen",
        lambda *a, **k: starts.append(a) or SimpleNamespace(poll=lambda: 1),
    )
    monkeypatch.setattr(
        module,
        "reap",
        lambda children, seconds: [{"component": n, "clean": True} for n, _ in children],
    )
    result = module.run({"timeout_seconds": 150, "cleanup_seconds": 5}, "a" * 64, work=tmp_path)
    assert len(starts) == 1
    assert result["first_failure"]["reason"] == "PREVIOUS_STAGE_EXITED"
    assert result["cleanup"][0]["clean"]


def test_inventory_is_readonly_and_unknown_is_not_zero(tmp_path):
    commands = []

    def runner(argv, **kw):
        commands.append(argv)
        return SimpleNamespace(stdout='{"ID":"foreign","MemUsage":"10MiB / 1GiB"}\n')

    result = workload_snapshot(tmp_path, runner=runner, proc=tmp_path)
    assert result["docker"][0]["ID"] == "foreign"
    assert result["external_reservations"] == "UNKNOWN"
    assert commands[0][3:5] == ["stats", "--no-stream"]


@pytest.mark.parametrize(
    "fault", ["normal", "low", "critical", "psi", "swap", "oom", "identity", "gap", "missing"]
)
def test_guest_proc_gate_validates_observation_and_pressure(tmp_path, fault):
    module = load_supervisor()
    (tmp_path / "self").mkdir()
    (tmp_path / "pressure").mkdir()
    (tmp_path / "self/stat").write_text("1 (fixture) " + " ".join(["0"] * 19 + ["100"]))

    def memory(available=3 * GIB, swap=0):
        (tmp_path / "meminfo").write_text(
            f"MemAvailable: {available // 1024} kB\nSwapTotal: {GIB // 1024} kB\nSwapFree: {(GIB - swap) // 1024} kB\n"
        )

    memory()
    (tmp_path / "vmstat").write_text("oom_kill 0\n")
    for kind in ("memory", "cpu"):
        (tmp_path / "pressure" / kind).write_text(
            "some avg10=0 avg60=0 avg300=0 total=0\nfull avg10=0 avg60=0 avg300=0 total=0\n"
        )
    now = [0.0]
    gate = module.ResourceGate(
        SimulationResourcePolicy().model_dump(mode="json"), proc=tmp_path, clock=lambda: now[0]
    )
    assert gate.check()
    now[0] = 0.5
    if fault == "low":
        memory(2 * GIB - 1024)
    if fault == "critical":
        memory(GIB - 1024)
    if fault == "swap":
        memory(swap=512 * 1024**2 + 1024)
    if fault == "psi":
        (tmp_path / "pressure/memory").write_text("some avg10=21\nfull avg10=0\n")
    if fault == "oom":
        (tmp_path / "vmstat").write_text("oom_kill 1\n")
    if fault == "identity":
        (tmp_path / "self/stat").write_text("1 (fixture) " + " ".join(["0"] * 19 + ["101"]))
    if fault == "gap":
        now[0] = 3.01
    if fault == "missing":
        (tmp_path / "meminfo").unlink()
    if fault in ("normal", "low"):
        assert gate.check() == (fault == "normal")
        assert len(gate.rows) == 2
    else:
        with pytest.raises((RuntimeError, OSError)):
            gate.check()


def test_balanced_policy_content_tamper_blocks(simulation_case):
    from adaptive_agent_harness.runtime.px4_simulation import verify_support

    scope = balanced(simulation_case[0])
    verify_support(scope)
    (Path(scope.support_root) / "simulation-resource-policy.json").write_text("{}")
    with pytest.raises(ValueError, match="CHANGED"):
        verify_support(scope)


def test_inventory_identifies_relative_project_invocation_by_cwd(tmp_path):
    proc = tmp_path / "proc"
    process = proc / "123"
    process.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    (process / "cwd").symlink_to(project, target_is_directory=True)
    (process / "stat").write_text("123 (fixture) " + " ".join(["0"] * 19 + ["456"]))
    (process / "cmdline").write_bytes(b".venv/bin/python\0-m\0pytest\0")
    (process / "status").write_text("VmRSS: 10 kB\nVmSwap: 0 kB\n")
    result = workload_snapshot(
        project, proc=proc, runner=lambda *a, **kw: SimpleNamespace(stdout="")
    )
    assert result["processes"][0]["pid"] == 123
    assert result["processes"][0]["starttime"] == 456
    assert result["process_scan_complete"]
