"""MOG2 evidence gate reusing the Phase14 ABBA/block-bootstrap implementation."""

import math
import statistics

from adaptive_agent_harness.benchmark.paired import block_bootstrap, schedule
from adaptive_agent_harness.contracts.edge_validation import EdgeBenchmarkPlan, EdgeBenchmarkRecord


def analyze_vision_trial(plan: EdgeBenchmarkPlan, records: tuple[EdgeBenchmarkRecord, ...]) -> dict:
    """No outlier removal, simulated-to-live promotion or missing-value substitution.

    This validates typed evidence, not its truth at the source. The host adapter
    must authenticate every Receipt/Collector/measurement digest before calling.
    Latency percentiles describe whole Agent runs, never per-frame camera latency.
    """
    plan = EdgeBenchmarkPlan.model_validate_json(plan.model_dump_json())
    records = tuple(EdgeBenchmarkRecord.model_validate_json(r.model_dump_json()) for r in records)
    expected = schedule(plan.blocks)
    if len(records) > len(expected) or len({r.run_id for r in records}) != len(records):
        raise ValueError("EDGE_BENCHMARK_DUPLICATE_OR_EXCESS_RUN")
    identities = (
        "source_sha256",
        "input_sha256",
        "image_id",
        "dependency_lock_sha256",
        "measurement_sha256",
    )
    for i, row in enumerate(records):
        if row.order != i or (row.arm, row.block, row.warmup) != expected[i]:
            raise ValueError("EDGE_BENCHMARK_ABBA_ORDER")
        if i and row.started_monotonic < records[i - 1].completed_monotonic:
            raise ValueError("EDGE_BENCHMARK_CONCURRENT_RUNS")
        if any(getattr(row, key) != getattr(plan, key) for key in identities):
            raise ValueError("EDGE_BENCHMARK_CONDITIONS_CHANGED")
        if row.configuration_sha256 != (
            plan.baseline_configuration_sha256
            if row.arm == "A"
            else plan.candidate_configuration_sha256
        ):
            raise ValueError("EDGE_BENCHMARK_CONFIGURATION_CHANGED")
    reasons = []
    if len(records) != 22:
        reasons.append("INCOMPLETE_22_RUN_TRIAL")
    if any(r.evidence != "MEASURED" for r in records) or not records:
        reasons.append("LIVE_EVIDENCE_REQUIRED")
    for row in records:
        limit = plan.baseline_ram_bytes if row.arm == "A" else plan.candidate_ram_bytes
        if not (
            row.exit_code == 0
            and row.timed_out is False
            and row.oom is False
            and row.processed_frames == plan.frames
            and row.wall_seconds is not None
            and row.cpu_seconds_final is not None
            and row.lifetime_peak_rss_bytes is not None
            and row.lifetime_peak_rss_swap_bytes == row.lifetime_peak_rss_bytes
            and row.kernel_swap_disabled is True
            and row.lifetime_peak_rss_swap_bytes <= limit
            and row.queue_drops == 0
            and row.storage_bytes is not None
            and row.storage_bytes <= 64 * 1024**2
            and row.functional_output_sha256 is not None
            and row.raw_output_sha256 is not None
            and row.output_schema_verified
            and row.resource_limits_verified
            and row.audit_verified
            and row.independent_restore_verified
            and row.cleanup_verified
        ):
            reasons.append("INCOMPLETE_OR_FAILED_MEASUREMENT:" + str(row.order))
    if records and len({r.functional_output_sha256 for r in records}) != 1:
        reasons.append("FUNCTIONAL_OUTPUT_MISMATCH")
    output = {
        "status": "HOLD",
        "optimization_verified": False,
        "reasons": reasons,
        "recorded_runs": len(records),
        "warmup_runs": sum(r.warmup for r in records),
        "latency_scope": plan.latency_scope,
        "memory_scope": plan.memory_scope,
        "benchmark_live_verified": not reasons,
        "baseline": _summary([r for r in records if not r.warmup and r.arm == "A"]),
        "adapted": _summary([r for r in records if not r.warmup and r.arm == "B"]),
        "statistics": None,
    }
    if reasons:
        return output
    pairs = [
        tuple(
            statistics.mean(
                r.wall_seconds
                for r in records
                if not r.warmup and r.block == block and r.arm == arm
            )
            for arm in "AB"
        )
        for block in range(plan.blocks)
    ]
    stats = block_bootstrap(pairs, samples=plan.bootstrap_samples, seed=plan.bootstrap_seed)
    a, b = output["baseline"], output["adapted"]
    verified = (
        stats["bootstrap_95_ci_improvement_fraction"][0] >= plan.minimum_improvement
        and 1 - b["latency_p50_seconds"] / a["latency_p50_seconds"] >= plan.minimum_improvement
        and max(a["coefficient_variation"], b["coefficient_variation"]) <= plan.maximum_cv
    )
    output.update(status="ADAPTATION_EVALUATED", statistics=stats, optimization_verified=verified)
    return output


def _summary(rows: list[EdgeBenchmarkRecord]) -> dict:
    walls = [r.wall_seconds for r in rows]
    complete = bool(walls) and None not in walls
    cpu = [r.cpu_seconds_final for r in rows]
    peaks = [r.lifetime_peak_rss_swap_bytes for r in rows]
    frames = [r.processed_frames for r in rows]
    return {
        "runs": len(rows),
        "latency_p50_seconds": statistics.median(walls) if complete else None,
        "latency_p95_seconds": sorted(walls)[math.ceil(len(walls) * 0.95) - 1]
        if complete
        else None,
        "coefficient_variation": statistics.stdev(walls) / statistics.mean(walls)
        if complete and len(walls) > 1
        else None,
        "throughput_frames_per_second": sum(frames) / sum(walls)
        if complete and None not in frames
        else None,
        "mean_cpu_seconds": statistics.mean(cpu) if cpu and None not in cpu else None,
        "peak_rss_swap_bytes": max(peaks) if peaks and None not in peaks else None,
        "queue_drops": sum(r.queue_drops for r in rows)
        if rows and all(r.queue_drops is not None for r in rows)
        else None,
        "timeouts": sum(r.timed_out for r in rows)
        if rows and all(r.timed_out is not None for r in rows)
        else None,
        "oom": sum(r.oom for r in rows) if rows and all(r.oom is not None for r in rows) else None,
        "maximum_final_storage_bytes": max(r.storage_bytes for r in rows)
        if rows and all(r.storage_bytes is not None for r in rows)
        else None,
        "frame_latency_scope": "AGENT_TOTAL_MS_NON_WARMUP_FRAMES_NOT_CAMERA_END_TO_END",
        "per_run_frame_latency": [
            {
                "run_id": str(r.run_id),
                "p50_seconds": r.frame_latency_p50_seconds,
                "p95_seconds": r.frame_latency_p95_seconds,
                "observations": r.frame_latency_observations,
            }
            for r in rows
        ],
    }
