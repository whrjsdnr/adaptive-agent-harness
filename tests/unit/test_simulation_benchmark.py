"""Injected data only: no Agent entrypoint, Docker, ROS or simulation dispatch."""

import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.benchmark.paired import block_bootstrap, schedule
from adaptive_agent_harness.benchmark.simulation_paired import (
    analyze_simulation_trial,
    simulation_measurement_hash,
)
from adaptive_agent_harness.contracts.simulation_benchmark import (
    SimulationBenchmarkPlan,
    SimulationBenchmarkRun,
    SimulationBenchmarkTrial,
)
from adaptive_agent_harness.runtime.simulation_benchmark_entry import (
    message_fields,
    process_replay,
    read_json,
)


def trial(*, candidate=0.8, evidence="MEASURED"):
    plan = SimulationBenchmarkPlan(
        fixture_sha256="a" * 64,
        measurement_sha256=simulation_measurement_hash(),
        image_id="sha256:070ca77a7dfeda860c17f1dac7fa2352de6d920476250392bf035d60185d8a8b",
        capture_receipt_sha256="c" * 64,
        input_sha256="b" * 64,
    )
    rows = []
    for i, (arm, _block, _warm) in enumerate(schedule(5)):
        value = 1.0 if arm == "A" else candidate
        rows.append(
            SimulationBenchmarkRun(
                run_id=uuid4(),
                plan_sha256=plan.digest,
                input_sha256=plan.input_sha256,
                fixture_sha256=plan.fixture_sha256,
                arm=arm,
                order=i,
                evidence=evidence,
                started_monotonic=i * 3,
                finished_monotonic=i * 3 + 2,
                processing_mean_seconds=value,
                processing_p95_seconds=value * 1.1,
                processing_wall_seconds=value,
                processed=256,
                output_sha256="d" * 64,
                final_cpu_seconds=0.5,
                lifetime_rss_bytes=1024,
                lifetime_rss_swap_bytes=1024,
                swap_disabled_kernel_verified=True,
                sampled_rss_swap_bytes=512,
                queue_capacity=1,
                queue_peak=1,
                queue_drops=0,
                invalid_outputs=0,
                exit_code=0,
                timeout=False,
                cleanup_verified=True,
                audit_verified=True,
                policy_verified=True,
                core_fit=True,
                receipt_path="/tmp/synthetic-only.json",
                receipt_sha256="e" * 64,
            )
        )
    return SimulationBenchmarkTrial(plan=plan, runs=tuple(rows), status="COMPLETED")


def test_shared_phase11_statistics_preserve_whole_blocks():
    result = block_bootstrap([(1.0, 0.8)] * 5)
    assert result["bootstrap_unit"] == "WHOLE_ABBA_BLOCK"
    assert result["bootstrap_95_ci_improvement_fraction"] == pytest.approx([0.2, 0.2])
    assert result["paired_block_effect_dz"] is None
    assert len(schedule(5)) == 22
    with pytest.raises(ValueError):
        block_bootstrap([(1.0, 0.8)] * 4)


@pytest.mark.parametrize(
    "candidate,expected",
    [(0.8, "OPTIMIZATION_VERIFIED"), (1.0, "ADAPTATION_EVALUATED"), (1.2, "ADAPTATION_EVALUATED")],
)
def test_injected_strict_improvement_decisions(candidate, expected):
    result = analyze_simulation_trial(trial(candidate=candidate))
    assert result["status"] == expected
    assert result["baseline"]["count"] == result["adapted"]["count"] == 10
    assert result["automatic_adoption"] is False
    assert result["absolute_latency_seconds"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"evidence": "SIMULATED"},
        {"final_cpu_seconds": None},
        {"lifetime_rss_swap_bytes": None},
        {"timeout": True},
        {"cleanup_verified": False},
        {"audit_verified": False},
        {"core_fit": False},
        {"queue_drops": 1},
        {"output_sha256": "f" * 64},
    ],
)
def test_unknown_resources_failures_and_simulation_never_verify(change):
    value = trial()
    rows = list(value.runs)
    rows[3] = rows[3].model_copy(update=change)
    assert (
        analyze_simulation_trial(value.model_copy(update={"runs": tuple(rows)}))["status"] == "HOLD"
    )


@pytest.mark.parametrize(
    "change", [{"input_sha256": "f" * 64}, {"order": 0}, {"run_id": None}, {"started_monotonic": 0}]
)
def test_schedule_input_identity_and_overlap_reject(change):
    value = trial()
    rows = list(value.runs)
    if "run_id" in change:
        change = {"run_id": rows[0].run_id}
    rows[3] = rows[3].model_copy(update=change)
    with pytest.raises(ValueError):
        analyze_simulation_trial(value.model_copy(update={"runs": tuple(rows)}))


def test_memory_proof_and_single_variable_contract():
    value = trial()
    with pytest.raises(ValidationError):
        SimulationBenchmarkRun.model_validate(
            {**value.runs[0].model_dump(), "swap_disabled_kernel_verified": False}
        )
    with pytest.raises(ValidationError):
        SimulationBenchmarkPlan.model_validate(
            {**value.plan.model_dump(), "adapted_affinity": (0,)}
        )
    with pytest.raises(ValidationError):
        SimulationBenchmarkPlan.model_validate(
            {**value.plan.model_dump(), "capture_receipt_sha256": None}
        )


def test_entry_replays_exact_fields_and_oracle_without_importing_agent(tmp_path):
    class Fake:
        @staticmethod
        def summarize(key, message):
            return True, str(message.arming_state) * 64, str(message.nav_state) * 64

    capture = {
        "fixture_sha256": "a" * 64,
        "records": [
            {
                "key": "vehicle_status",
                "fields": {"arming_state": 1, "nav_state": 2},
                "expected": [True, "1" * 64, "2" * 64],
            }
        ],
    }
    measured = process_replay(Fake, capture)
    assert measured["processed"] == 256 and measured["invalid_outputs"] == 0
    assert measured["queue_scope"].startswith("Synchronous")
    capture["records"][0]["expected"][1] = "f" * 64
    assert process_replay(Fake, capture)["invalid_outputs"] == 256
    with pytest.raises(ValueError):
        message_fields("control", SimpleNamespace())
    path = tmp_path / "input.json"
    path.write_text(json.dumps(capture))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert read_json(path, digest=digest) == capture
    with pytest.raises(ValueError):
        read_json(path, digest="0" * 64)


def test_partial_abba_preserves_observations_without_interval():
    value = trial()
    partial = value.model_copy(update={"runs": value.runs[:6], "status": "FAILED"})
    result = analyze_simulation_trial(partial)
    assert result["status"] == "HOLD" and result["confidence_interval"] is None
    assert result["baseline"]["count"] == result["adapted"]["count"] == 2


def test_changed_method_and_absent_measurements_do_not_upgrade_verdict(monkeypatch):
    import adaptive_agent_harness.benchmark.simulation_paired as paired

    value = trial()
    monkeypatch.setattr(paired, "simulation_measurement_hash", lambda: "f" * 64)
    assert paired.analyze_simulation_trial(value)["reason"] == "MEASUREMENT_METHOD_CHANGED"
    empty = value.model_copy(update={"runs": (), "status": "PREPARED"})
    result = paired.analyze_simulation_trial(empty)
    assert result["baseline"]["timeouts"] is None
    assert result["baseline"]["mean_final_cpu_seconds"] is None
    assert result["benchmark_live_verified"] is False


@pytest.mark.parametrize("outcome", ["success", "failure", "timeout"])
def test_entry_wait4_cpu_lifetime_rss_and_cleanup_use_synthetic_child(
    tmp_path, monkeypatch, outcome
):
    from pathlib import Path

    from adaptive_agent_harness.runtime import simulation_benchmark_entry as entry

    original_write, original_read = entry.write_json, entry.read_json
    monkeypatch.setattr(
        entry, "write_json", lambda path, value: original_write(tmp_path / Path(path).name, value)
    )
    monkeypatch.setattr(
        entry,
        "read_json",
        lambda path, **kwargs: original_read(tmp_path / Path(path).name, **kwargs),
    )
    original_text = Path.read_text
    kernel = {
        "cpu.max": "200000 100000",
        "memory.max": str(3 * 1024**3),
        "memory.swap.max": "0",
        "pids.max": "128",
    }
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda path, *args, **kwargs: (
            kernel[path.name]
            if path.parent == Path("/sys/fs/cgroup") and path.name in kernel
            else original_text(path, *args, **kwargs)
        ),
    )

    def fake_child(_):
        if outcome == "failure":
            raise ValueError("synthetic first failure")
        if outcome == "timeout":
            entry.time.sleep(5)
        return {"synthetic_test_only": True}

    monkeypatch.setattr(entry, "child_work", fake_child)
    if outcome == "timeout":
        ticks = iter(range(0, 100000, 31))
        monkeypatch.setattr(entry.time, "monotonic", lambda: float(next(ticks)))
    code = entry.supervise(
        {"mode": "capture", "fixture_sha256": "a" * 64, "affinity": [0, 1], "input_sha256": None}
    )
    result = original_read(tmp_path / "agent-benchmark.json")
    assert (code == 0) == (outcome == "success")
    assert result["timeout"] == (outcome == "timeout")
    assert result["cleanup_verified"] and result["final_cpu_seconds"] >= 0
    assert result["lifetime_rss_swap_bytes"] == result["lifetime_rss_bytes"] > 0
