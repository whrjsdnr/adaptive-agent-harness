"""Serial ABBA measurement and block-preserving bootstrap; no permission issuer."""

import math
import random
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from adaptive_agent_harness.benchmark.personal import (
    LocalCPUBackend,
    _write,
    benchmark_result,
    verify_plan,
)
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.llm import SessionAudit, SessionEvent
from adaptive_agent_harness.contracts.paired_benchmark import (
    PairedBenchmarkPlan,
    PairedBenchmarkState,
    PairedRecord,
)
from adaptive_agent_harness.contracts.personal_benchmark import PersonalBenchmarkReceipt
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore


def schedule(blocks: int) -> tuple[tuple[str, int | None, bool], ...]:
    if not 5 <= blocks <= 20:
        raise ValueError("ABBA_BLOCK_COUNT_INVALID")
    return (("A", None, True), ("B", None, True)) + tuple(
        (arm, block, False) for block in range(blocks) for arm in "ABBA"
    )


def block_bootstrap(pairs, *, samples=2000, seed=0) -> dict:
    """Shared Phase11 whole-block statistics; callers supply verified paired evidence."""
    if not 5 <= len(pairs) <= 20 or not 1000 <= samples <= 10000:
        raise ValueError("ABBA_BOOTSTRAP_SIZE_INVALID")
    if any(not math.isfinite(x) or x <= 0 for pair in pairs for x in pair):
        raise ValueError("ABBA_BOOTSTRAP_NONFINITE")
    rng = random.Random(seed)
    ratios = []
    for _ in range(samples):
        drawn = rng.choices(pairs, k=len(pairs))
        ratio = 1 - sum(b for a, b in drawn) / sum(a for a, b in drawn)
        if not math.isfinite(ratio):
            raise ValueError("ABBA_BOOTSTRAP_NONFINITE")
        ratios.append(ratio)
    ratios.sort()
    low = ratios[math.floor(0.025 * (len(ratios) - 1))]
    high = ratios[math.ceil(0.975 * (len(ratios) - 1))]
    deltas = [a - b for a, b in pairs]
    std = statistics.stdev(deltas)
    return dict(
        bootstrap_95_ci_improvement_fraction=[low, high],
        paired_block_mean_difference_seconds=statistics.mean(deltas),
        paired_block_effect_dz=statistics.mean(deltas) / std if std > 0 else None,
        bootstrap_unit="WHOLE_ABBA_BLOCK",
        reason="BLOCK_BOOTSTRAP",
        direction="IMPROVED" if low > 0 else "REGRESSED" if high < 0 else "INCONCLUSIVE",
    )


def _success(record: PairedRecord) -> bool:
    obs = record.receipt.observation
    return (
        record.receipt.benchmark.functional_validation.status == "PASS"
        and obs.exit_code == 0
        and not obs.timed_out
        and obs.error_code is None
        and obs.output_matches
        and obs.monitoring_verified
        and obs.cleanup_verified
        and obs.cpu_seconds_final is not None
        and obs.sampled_peak_rss_swap_bytes is not None
    )


def _summary(rows) -> dict:
    values = [r.receipt.observation.wall_seconds for r in rows]
    mean = statistics.mean(values) if values else None
    std = statistics.stdev(values) if len(values) > 1 else None
    successes = [r for r in rows if _success(r)]
    cpu = [r.receipt.observation.cpu_seconds_final for r in rows]
    ram = [r.receipt.observation.sampled_peak_rss_swap_bytes for r in rows]
    return {
        "count": len(rows),
        "mean_seconds": mean,
        "median_seconds": statistics.median(values) if values else None,
        "p95_seconds": sorted(values)[math.ceil(len(values) * 0.95) - 1] if values else None,
        "standard_deviation_seconds": std,
        "coefficient_variation": std / mean if std is not None else None,
        "throughput_hashes_per_second": len(successes) * 32000 / sum(values) if values else None,
        "mean_cpu_seconds": statistics.mean(cpu) if cpu and None not in cpu else None,
        "sampled_peak_tree_rss_swap_bytes": max(ram) if ram and None not in ram else None,
        "success_rate": len(successes) / len(rows) if rows else None,
        "timeouts": sum(r.receipt.observation.timed_out for r in rows),
        "failed_measurements_retained": len(rows) - len(successes),
    }


def analyze(state: PairedBenchmarkState) -> dict:
    """Intervals describe independent ABBA block clusters, not independent runs.

    No dropped failures/outliers, pseudoreplicated individual resampling or synthetic
    success claims. Missing measurements or simulated evidence cannot verify Live.
    """
    expected = schedule(state.plan.blocks)
    records = state.records
    if len(records) > len(expected):
        raise ValueError("ABBA_ORDER_INVALID")
    for i, r in enumerate(records):
        if (r.arm, r.block, r.warmup) != expected[i] or r.order != i:
            raise ValueError("ABBA_ORDER_INVALID")
        if i and r.started_monotonic < records[i - 1].completed_monotonic:
            raise ValueError("ABBA_OVERLAP_INVALID")
        plan = state.plan.baseline if r.arm == "A" else state.plan.adapted
        benchmark = r.receipt.benchmark
        if (
            r.receipt.plan_sha256 != state.plan.digest
            or r.receipt.approval_id != state.approval_id
            or benchmark.agent_id != plan.agent.agent_id
            or benchmark.agent_source_sha256 != plan.agent.source.content_sha256
            or benchmark.harness_id != plan.harness.harness_id
            or content_hash(benchmark.host.model_dump(mode="json"))
            != content_hash(plan.host.model_dump(mode="json"))
            or content_hash(benchmark.target.model_dump(mode="json"))
            != content_hash(plan.target.model_dump(mode="json"))
            or benchmark.harness_sha256 != content_hash(plan.harness.model_dump(mode="json"))
            or benchmark.conditions.input_sha256 != plan.source_files["workload.json"]
            or benchmark.conditions.seed != 0
            or benchmark.execution_evidence != r.receipt.observation.evidence
        ):
            raise ValueError("ABBA_EVIDENCE_BINDING_INVALID")
    if len({r.receipt.run_id for r in records}) != len(records):
        raise ValueError("ABBA_DUPLICATE_RUN")
    measured = [r for r in records if not r.warmup]
    fingerprints = {
        (
            r.receipt.benchmark.conditions.environment_sha256,
            r.receipt.benchmark.conditions.input_sha256,
            r.receipt.benchmark.conditions.evaluator_sha256,
        )
        for r in measured
    }
    if len(fingerprints) > 1:
        raise ValueError("ABBA_ENVIRONMENT_DIFFER")
    output = {
        "status": "INCONCLUSIVE",
        "direction": "INCONCLUSIVE",
        "baseline": _summary([r for r in measured if r.arm == "A"]),
        "adapted": _summary([r for r in measured if r.arm == "B"]),
        "warmups": sum(r.warmup for r in records),
        "evidence": sorted({r.receipt.observation.evidence for r in records}),
        "bootstrap_95_ci_improvement_fraction": None,
        "paired_block_effect_dz": None,
        "block_count": state.plan.blocks,
        "operational_improvement_verified": False,
        "automatic_adoption": False,
        "reason": "INCOMPLETE_OR_FAILED_OR_SIMULATED",
        "outliers_removed": 0,
    }
    if (
        len(records) != len(expected)
        or state.status != "COMPLETED"
        or not all(map(_success, records))
    ):
        return output
    pairs = []
    for block in range(state.plan.blocks):
        group = [r for r in measured if r.block == block]
        pairs.append(
            tuple(
                statistics.mean(r.receipt.observation.wall_seconds for r in group if r.arm == arm)
                for arm in "AB"
            )
        )
    output.update(
        block_bootstrap(pairs, samples=state.plan.bootstrap_samples, seed=state.plan.bootstrap_seed)
    )
    low = output["bootstrap_95_ci_improvement_fraction"][0]
    live = output["evidence"] == ["MEASURED"]
    if live and (
        any(
            r.receipt.observation.output_sha256 is None
            or r.receipt.observation.lifetime_peak_rss_bytes is None
            or r.receipt.observation.sampled_peak_rss_swap_bytes
            > (state.plan.baseline if r.arm == "A" else state.plan.adapted).ram_bytes
            for r in records
        )
        or len({r.receipt.observation.output_sha256 for r in records}) != 1
    ):
        output.update(reason="RESOURCE_OR_OUTPUT_EVIDENCE_INVALID", direction="INCONCLUSIVE")
        return output
    output["status"] = "BENCHMARK_RELIABILITY_VERIFIED" if live else "OFFLINE_VERIFIED"
    output["operational_improvement_verified"] = (
        live
        and low > 0
        and 1 - output["adapted"]["median_seconds"] / output["baseline"]["median_seconds"]
        >= state.plan.minimum_improvement
        and max(output[a]["coefficient_variation"] for a in ("baseline", "adapted"))
        <= state.plan.maximum_cv
    )
    return output


def measured_reasoning_support(support, trials):
    """Join actual Core-bound ABBA evidence, without changing Laya signal identity."""
    from adaptive_agent_harness.contracts.reasoning_support import (
        PairedMeasurementSummary,
        ReasoningSupport,
    )

    reports = []
    for trial in trials:
        trial = PairedBenchmarkState.model_validate_json(trial.model_dump_json())
        result = analyze(trial)
        cfg = trial.plan.adapted
        candidates = [
            c
            for c in support.core_constraints
            if c.parallelism
            and c.parallelism.workers == cfg.parallelism.workers
            and content_hash(c.resources.model_dump(mode="json"))
            == content_hash(cfg.harness.resource_limits.model_dump(mode="json"))
        ]
        if (
            result["status"] != "BENCHMARK_RELIABILITY_VERIFIED"
            or len(candidates) != 1
            or support.scoring is None
            or support.scoring.agent_sha256 != content_hash(cfg.agent.model_dump(mode="json"))
            or support.scoring.hardware_sha256
            != content_hash(cfg.target.hardware.model_dump(mode="json"))
        ):
            raise ValueError("REASONING_PAIRED_MEASUREMENTS_INVALID")
        reports.append(
            PairedMeasurementSummary(
                candidate_id=candidates[0].candidate_id,
                candidate_workers=cfg.parallelism.workers,
                source_sha256=cfg.agent.source.content_sha256,
                plan_sha256=trial.plan.digest,
                records_sha256=content_hash([r.model_dump(mode="json") for r in trial.records]),
                baseline_mean_seconds=result["baseline"]["mean_seconds"],
                candidate_mean_seconds=result["adapted"]["mean_seconds"],
                bootstrap_95_ci_improvement_fraction=result["bootstrap_95_ci_improvement_fraction"],
                direction=result["direction"],
            )
        )
    return ReasoningSupport.model_validate_json(
        support.model_copy(update={"paired_measurements": tuple(reports)}).model_dump_json()
    )


def progress(state: PairedBenchmarkState) -> dict:
    """Read-only presentation data. Never infer liveness from a checkpoint."""
    current = state.records[-1] if state.records else None
    result = analyze(state)
    return {
        "type": "benchmark_progress",
        "recorded_status": state.status,
        "current_liveness": "UNKNOWN",
        "completed_runs": len(state.records),
        "planned_runs": state.plan.execution_count,
        "pending_order": state.pending_order,
        "current_candidate": current.arm if current else None,
        "elapsed_seconds": current.receipt.observation.wall_seconds if current else None,
        "cpu_seconds": current.receipt.observation.cpu_seconds_final if current else None,
        "tree_rss_swap_bytes": current.receipt.observation.sampled_peak_rss_swap_bytes
        if current
        else None,
        "comparison": result,
        "execution_authority": False,
    }


class PairedBenchmarkRunner:
    """An exact new EXECUTE_AGENT grant covers the complete serial schedule.

    Existing exhausted four-run grants cannot match this distinct subject. This
    runner never manufactures a scope, approval or budget. Interrupted pending
    runs cannot be resumed/replayed through run(); only read-only inspection.
    """

    def __init__(self, backend=None):
        self.backend = backend or LocalCPUBackend()

    def run(self, plan: PairedBenchmarkPlan, approval: IntegrationApproval, *, on_progress=None):
        plan = PairedBenchmarkPlan.model_validate_json(plan.model_dump_json())
        approval = IntegrationApproval.model_validate_json(approval.model_dump_json())
        if (
            approval.action != IntegrationAction.EXECUTE
            or approval.status != "APPROVED"
            or approval.subject_sha256 != plan.digest
            or min(plan.expires_at, approval.expires_at) <= datetime.now(UTC)
        ):
            raise ValueError("ABBA_EXACT_EXECUTE_APPROVAL_REQUIRED")
        verify_plan(plan.baseline)
        verify_plan(plan.adapted)
        root = Path(plan.output_root)
        no_symlink_ancestors(root)
        if root.is_relative_to(Path(plan.baseline.source_root)):
            raise ValueError("ABBA_OUTPUT_IN_SOURCE")
        root.mkdir(mode=0o700, parents=False, exist_ok=False)
        _write(root / "execution.once", plan.digest.encode())
        deadline = time.monotonic() + plan.execution_count * 35 + 5
        with SQLiteHarnessStateStore(root / "benchmark.sqlite") as store:
            state = PairedBenchmarkState(plan=plan, approval_id=approval.approval_id)
            for i, (arm, block, warmup) in enumerate(schedule(plan.blocks)):
                cfg = plan.baseline if arm == "A" else plan.adapted
                if (
                    min(
                        (plan.expires_at - datetime.now(UTC)).total_seconds(),
                        (approval.expires_at - datetime.now(UTC)).total_seconds(),
                        deadline - time.monotonic(),
                    )
                    < 35
                ):
                    state = self._save(
                        store, state, "ERROR", failure_code="DEADLINE", status="FAILED"
                    )
                    return state
                state = self._save(store, state, "REQUEST", pending_order=i)
                try:
                    files = verify_plan(cfg)
                    run_id = uuid4()
                    directory = root / str(run_id)
                    directory.mkdir(mode=0o700)
                    utc, mono = datetime.now(UTC), time.monotonic()
                    obs = self.backend.run(cfg, directory, files)
                    if not isinstance(self.backend, LocalCPUBackend):
                        obs = obs.model_copy(update={"evidence": "SIMULATED"})
                    result = benchmark_result(
                        cfg, obs, run_id, (i - 2) // 2 + 1 if i >= 2 else 1, warmup
                    )
                    record = PairedRecord(
                        order=i,
                        block=block,
                        arm=arm,
                        warmup=warmup,
                        started_at=utc,
                        completed_at=datetime.now(UTC),
                        started_monotonic=mono,
                        completed_monotonic=time.monotonic(),
                        receipt=PersonalBenchmarkReceipt(
                            run_id=run_id,
                            approval_id=approval.approval_id,
                            plan_sha256=plan.digest,
                            observation=obs,
                            benchmark=result,
                        ),
                    )
                except (ValueError, OSError, RuntimeError):
                    return self._save(
                        store, state, "ERROR", failure_code="MEASUREMENT_FAILED", status="FAILED"
                    )
                failed = not _success(record)
                state = self._save(
                    store,
                    state,
                    "ERROR" if failed else "RESPONSE",
                    records=(*state.records, record),
                    pending_order=None,
                    status="FAILED" if failed else "RUNNING",
                )
                try:
                    _write(directory / "receipt.json", record.model_dump_json(indent=2).encode())
                except OSError:
                    self._save(
                        store, state, "ERROR", status="FAILED", failure_code="RECEIPT_SAVE_FAILED"
                    )
                    raise
                if on_progress is not None:
                    on_progress(progress(state))
                if failed:
                    return state
            state = self._save(store, state, "RESPONSE", status="COMPLETED")
            if on_progress is not None:
                on_progress(progress(state))
            return state

    @staticmethod
    def _save(store, state, kind, **changes):
        state = state.model_copy(update=changes)
        event = SessionEvent(
            sequence=len(state.reports.audit) + 1,
            kind=kind,
            subject_sha256=state.plan.digest,
            result_sha256=content_hash([r.model_dump(mode="json") for r in state.records]),
            approval_reference=state.approval_id,
        )
        state = state.model_copy(
            update={"reports": SessionAudit(audit=(*state.reports.audit, event))}
        )
        store.save(state, operation="CHECKPOINT")
        return state
