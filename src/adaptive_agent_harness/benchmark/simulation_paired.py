"""Phase11 ABBA/bootstrap reused for captured ROS input; no execution authority."""

import math
import statistics
from pathlib import Path

from adaptive_agent_harness.benchmark.paired import block_bootstrap, schedule
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.simulation_benchmark import SimulationBenchmarkTrial


def simulation_measurement_hash() -> str:
    root = Path(__file__).parents[1]
    names = (
        "benchmark/paired.py",
        "benchmark/simulation_paired.py",
        "contracts/simulation_benchmark.py",
        "runtime/simulation_benchmark_entry.py",
        "runtime/simulation_benchmark_supervisor.py",
    )
    return content_hash({n: (root / n).read_text() for n in names})


def analyze_simulation_trial(trial: SimulationBenchmarkTrial) -> dict:
    trial = SimulationBenchmarkTrial.model_validate_json(trial.model_dump_json())
    expected = schedule(trial.plan.blocks)
    ids = set()
    for index, run in enumerate(trial.runs):
        if (run.order, run.arm) != (index, expected[index][0]) or run.run_id in ids:
            raise ValueError("SIMULATION_ABBA_ORDER_OR_DUPLICATE")
        if (
            run.plan_sha256 != trial.plan.digest
            or run.input_sha256 != trial.plan.input_sha256
            or run.fixture_sha256 != trial.plan.fixture_sha256
        ):
            raise ValueError("SIMULATION_ABBA_INPUT_OR_PLAN_CHANGED")
        if index and run.started_monotonic < trial.runs[index - 1].finished_monotonic:
            raise ValueError("SIMULATION_ABBA_OVERLAP")
        ids.add(run.run_id)
    groups = {arm: [r for r in trial.runs[2:] if r.arm == arm] for arm in "AB"}
    summaries = {}
    for arm, rows in groups.items():
        means = [r.processing_mean_seconds for r in rows]
        summaries[arm] = {
            "count": len(rows),
            "mean_processing_seconds": statistics.mean(means) if rows else None,
            "median_processing_seconds": statistics.median(means) if rows else None,
            "p95_run_processing_seconds": sorted(r.processing_p95_seconds for r in rows)[
                math.ceil(len(rows) * 0.95) - 1
            ]
            if rows
            else None,
            "p95_scope": "Nearest-rank P95 of run-level P95s; not pooled event P95",
            "throughput_records_per_second": sum(r.processed for r in rows)
            / sum(r.processing_wall_seconds for r in rows)
            if rows
            else None,
            "mean_final_cpu_seconds": statistics.mean(r.final_cpu_seconds for r in rows)
            if rows and all(r.final_cpu_seconds is not None for r in rows)
            else None,
            "lifetime_rss_swap_peak_bytes": max(r.lifetime_rss_swap_bytes for r in rows)
            if rows and all(r.lifetime_rss_swap_bytes is not None for r in rows)
            else None,
            "queue_peak": max((r.queue_peak for r in rows), default=None),
            "container_cpu_percent_peak": max(
                (
                    r.container_cpu_percent_peak
                    for r in rows
                    if r.container_cpu_percent_peak is not None
                ),
                default=None,
            ),
            "container_memory_sampled_peak_bytes": max(
                (
                    r.container_memory_sampled_peak_bytes
                    for r in rows
                    if r.container_memory_sampled_peak_bytes is not None
                ),
                default=None,
            ),
            "queue_drops": sum(r.queue_drops for r in rows) if rows else None,
            "timeouts": sum(r.timeout for r in rows) if rows else None,
            "failures": sum(r.exit_code != 0 or r.invalid_outputs > 0 for r in rows)
            if rows
            else None,
            "success_rate": sum(
                r.exit_code == 0 and not r.timeout and r.invalid_outputs == 0 for r in rows
            )
            / len(rows)
            if rows
            else None,
            "sampled_rss_swap_peak_bytes": max(r.sampled_rss_swap_bytes for r in rows)
            if rows and all(r.sampled_rss_swap_bytes is not None for r in rows)
            else None,
            "coefficient_variation": statistics.stdev(means) / statistics.mean(means)
            if len(means) > 1 and statistics.mean(means) > 0
            else None,
        }
    out = {
        "status": "HOLD",
        "reason": "INCOMPLETE_OR_UNVERIFIED_EVIDENCE",
        "baseline": summaries["A"],
        "adapted": summaries["B"],
        "confidence_interval": None,
        "optimization_verified": False,
        "benchmark_live_verified": False,
        "adaptation_evaluated": False,
        "recorded_replay_runs": len(trial.runs),
        "automatic_adoption": False,
        "absolute_latency_seconds": None,
        "publisher_loss": None,
        "measurement_scope": "Fixed-input replay of Fixture summarize; online ROS transport is separate",
    }

    def safe(r):
        return (
            r.evidence == "MEASURED"
            and r.exit_code == 0
            and not r.timeout
            and r.cleanup_verified
            and r.audit_verified
            and r.policy_verified
            and r.core_fit
            and not r.queue_drops
            and not r.invalid_outputs
            and r.final_cpu_seconds is not None
            and r.processing_mean_seconds > 0
            and r.processed % trial.plan.rounds == 0
            and r.lifetime_rss_swap_bytes is not None
            and r.lifetime_rss_swap_bytes
            <= (trial.plan.baseline_ram_bytes if r.arm == "A" else trial.plan.adapted_ram_bytes)
        )

    if trial.plan.measurement_sha256 != simulation_measurement_hash():
        out["reason"] = "MEASUREMENT_METHOD_CHANGED"
        return out

    if (
        len(trial.runs) != len(expected)
        or trial.status != "COMPLETED"
        or not all(map(safe, trial.runs))
        or len({r.output_sha256 for r in trial.runs}) != 1
    ):
        return out
    pairs = [
        tuple(
            statistics.mean(
                r.processing_mean_seconds
                for i, r in enumerate(trial.runs)
                if expected[i][1] == block and r.arm == arm
            )
            for arm in "AB"
        )
        for block in range(trial.plan.blocks)
    ]
    stats = block_bootstrap(pairs, samples=trial.plan.bootstrap_samples)
    improvement = (
        1
        - summaries["B"]["median_processing_seconds"] / summaries["A"]["median_processing_seconds"]
    )
    improved = (
        stats["bootstrap_95_ci_improvement_fraction"][0] > 0
        and improvement >= 0.05
        and max(summaries[a]["coefficient_variation"] for a in "AB") <= 0.10
    )
    out.update(
        status="OPTIMIZATION_VERIFIED" if improved else "ADAPTATION_EVALUATED",
        reason="BLOCK_BOOTSTRAP",
        confidence_interval=stats,
        optimization_verified=improved,
        median_improvement_fraction=improvement,
        benchmark_live_verified=True,
        adaptation_evaluated=True,
    )
    return out
