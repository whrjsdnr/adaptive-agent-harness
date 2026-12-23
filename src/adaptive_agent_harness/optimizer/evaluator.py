"""Objective quality evaluation and conservative reuse of Phase 5B comparisons."""

from collections.abc import Sequence
from typing import TYPE_CHECKING

from adaptive_agent_harness.benchmark.comparison import BenchmarkComparisonEngine, signature
from adaptive_agent_harness.contracts import (
    BenchmarkResult,
    CandidateDecision,
    EvidenceKind,
    ResourceLimits,
    known,
)
from adaptive_agent_harness.contracts.campaign import CandidateObservation
from adaptive_agent_harness.contracts.optimization import ComparisonPolicy, ExperimentComparison
from adaptive_agent_harness.contracts.runtime import BaselineResult

if TYPE_CHECKING:
    from adaptive_agent_harness.contracts.mock_optimization import SimulatedComparison


def _cpu_budget_exceeded(results: Sequence[BenchmarkResult], cpu_cores: float) -> bool:
    for result in results:
        if result.conditions.warmup:
            continue
        metrics = {m.name: m.value for m in result.metrics}
        cpu, wall = metrics.get("cpu_seconds"), metrics.get("wall_clock")
        # Missing metrics remain subject to the comparison's UNKNOWN/count gates.
        if cpu is not None and wall is not None and cpu > cpu_cores * wall:
            return True
    return False


class ExperimentEvaluator:
    def evaluate_io_candidate(self, candidate, context) -> CandidateObservation:
        """Pure bound accounting + historical replay. No inferred speedup or invented PSI."""
        import math

        from adaptive_agent_harness.contracts.base import content_hash
        from adaptive_agent_harness.contracts.io_adaptation import IOAdaptationInput, IOStrategy
        from adaptive_agent_harness.runtime.resource_reassessment import replay_io_readiness

        context = IOAdaptationInput.model_validate(context)
        if (
            candidate.binding.agent_source_sha256 != context.agent_source_sha256
            or candidate.binding.hardware_sha256 != context.target_hardware_sha256
        ):
            raise ValueError("IO_CANDIDATE_AGENT_HARDWARE_BINDING")
        strategy = IOStrategy.from_controls(candidate.controls)
        replay = replay_io_readiness(
            [row.model_dump() for row in context.samples],
            strategy,
            maximum_seconds=context.maximum_seconds,
        )
        gates = {
            "durable_atomic_publish": strategy.fsync == "FULL_FILE_AND_DIRECTORY",
            "serial_files": strategy.parallel_files == 1,
            "immutable_source": strategy.resume != "HARDLINK",
            "resume_integrity": context.resume_verified,
            "local_storage_bound": context.profile.identity.get("windows_mount") is False
            if strategy.location == "BOUND_LOCAL_ROOT"
            else None,
            "implementation_supported": True if strategy.supported else None,
            "time_lower_bound_fits": context.payload_bytes / strategy.stream_bytes_per_second
            + strategy.wait_seconds
            < context.maximum_seconds,
            "recorded_pressure_window_covered": (
                context.tail_pressure_seconds == 0
                or strategy.wait_seconds >= context.tail_pressure_seconds + 10
            ),
            "agent_unchanged": True,
            "offline_only": candidate.execution_authority is False,
        }
        wait_estimate = None
        if context.materialization_trace:
            from adaptive_agent_harness.runtime.resource_reassessment import (
                observed_pause_accounting,
                replay_materialization_wait,
            )

            replay = replay_materialization_wait(context, strategy)
            account = observed_pause_accounting(context.samples)
            projected = (
                context.payload_bytes
                / strategy.stream_bytes_per_second
                * account["pause_to_active_ratio"]
            )
            wait_estimate = {
                **account,
                "projected_pause_seconds": projected,
                "scope": "ESTIMATE_FROM_OBSERVED_PAUSE_ACTIVE_RATIO_NOT_THROUGHPUT_MEASUREMENT",
                "future_pressure_and_completion": "UNKNOWN",
            }
            gates.update(
                wait_share_within_half_session=strategy.pause_budget_seconds
                <= context.maximum_seconds / 2,
                recorded_pause_prefix_safe=None
                if replay.get("classification") == "INSUFFICIENT_OBSERVATION"
                else replay["reason"] is None,
                workload_wait_estimate_covered=strategy.pause_budget_seconds >= projected,
                time_lower_bound_fits=context.payload_bytes / strategy.stream_bytes_per_second
                + strategy.wait_seconds
                + strategy.pause_budget_seconds
                < context.maximum_seconds,
            )
            if context.terminal_pause_seconds is not None:
                gates["single_pause_within_total_budget"] = (
                    strategy.single_pause_seconds <= strategy.pause_budget_seconds
                )
        metrics = {
            "working_buffer_bound": float(strategy.chunk_bytes + strategy.hash_buffer_bytes),
            "write_rate_cap": float(strategy.stream_bytes_per_second),
            "checkpoint_commit_count": float(
                math.ceil(context.payload_files / strategy.checkpoint_files)
            ),
            "checkpoint_loss_bound": float(strategy.checkpoint_files),
            "configured_wait_cap": float(strategy.wait_seconds),
            "observed_wait": replay["observed_wait_seconds"],
            "transfer_lower_bound": context.payload_bytes / strategy.stream_bytes_per_second,
            "inference_fps": None,
            "io_latency": None,
        }
        if context.materialization_trace:
            metrics["configured_wait_cap"] += strategy.pause_budget_seconds
        if context.terminal_pause_seconds is not None:
            # Equal throughput bounds must prefer the smaller exposure window.
            metrics["configured_wait_cap"] += strategy.single_pause_seconds
        classification = replay.get("classification", "EVALUABLE")
        if any(v is False for k, v in gates.items() if k != "recorded_pause_prefix_safe"):
            classification = "POLICY_UNSAFE"
        elif classification == "EVALUABLE" and any(v is None for v in gates.values()):
            classification = "UNKNOWN"
        return CandidateObservation(
            candidate_sha256=content_hash(candidate.model_dump(mode="json")),
            evidence_scope=context.evidence_scope,
            gates=gates,
            metrics=metrics,
            units={
                "working_buffer_bound": "DERIVED_BYTES_NOT_RSS",
                "write_rate_cap": "CONFIGURED_BYTES_PER_SECOND_NOT_THROUGHPUT",
                "checkpoint_commit_count": "DERIVED_COUNT_NOT_TIMING",
                "checkpoint_loss_bound": "CONFIGURED_FILES_NOT_LOST_DATA",
                "configured_wait_cap": "CONFIGURED_SECONDS_WITHIN_EXISTING_DEADLINE",
                "observed_wait": "RECORDED_SECONDS_NOT_COUNTERFACTUAL_RUNTIME",
                "transfer_lower_bound": "LOWER_BOUND_SECONDS_NOT_PREDICTED_RUNTIME",
                "inference_fps": "UNKNOWN",
                "io_latency": "UNKNOWN",
            },
            provenance_sha256=content_hash(context.model_dump(mode="json")),
            diagnostics={
                **({"workload_wait_estimate": wait_estimate} if wait_estimate is not None else {}),
                "strategy": strategy.model_dump(),
                "storage_fingerprint": context.profile.fingerprint,
                "hardware_fingerprint": candidate.binding.hardware_sha256,
                "replay": replay,
                "evaluation_classification": classification,
                "expected_effect": "Reduce configured I/O burst/memory bounds; real throughput and Host PSI effect UNKNOWN",
                "risk": "More small reads or longer wall time; checkpoint frequency changes durability exposure and commit overhead",
                "performance_verified": False,
            },
        )

    def select_io_candidates(self, observations) -> dict:
        """Mandatory gates, Pareto accounting, then explicit conservative review preference."""
        result = self.pareto_harness_candidates(
            observations,
            required_gates=tuple(observations[0].gates),
            objectives={
                "working_buffer_bound": "min",
                "write_rate_cap": "min",
                "checkpoint_commit_count": "min",
                "checkpoint_loss_bound": "min",
                "configured_wait_cap": "min",
            },
        )
        pool = [r for r in observations if r.candidate_sha256 in result["frontier"]]
        ordered = sorted(
            pool,
            key=lambda r: (
                r.metrics["write_rate_cap"],
                r.metrics["working_buffer_bound"],
                r.metrics["checkpoint_commit_count"],
                r.metrics["configured_wait_cap"],
                r.candidate_sha256,
            ),
        )
        result["review_candidate_sha256"] = ordered[0].candidate_sha256 if ordered else None
        result["review_preference"] = (
            "PARETO_THEN_MIN_CONFIGURED_WRITE_RATE_AND_BUFFER_BOUND_NO_WEIGHTED_PERFORMANCE_SCORE"
        )
        result["historical_readiness"] = (
            False
            if all(
                r.diagnostics["replay"]["state"] != "PREPARED_IN_RECORDED_PREFIX"
                for r in observations
            )
            else None
        )
        result["disposition"] = "REVIEW_ONLY_NOT_EXECUTABLE"
        return result

    def pareto_harness_candidates(
        self,
        observations: Sequence[CandidateObservation],
        *,
        required_gates: Sequence[str],
        objectives: dict[str, str],
    ) -> dict:
        """Safety gates first; unknown data cannot dominate. No scalar score or Live claim."""
        from adaptive_agent_harness.contracts.campaign import CandidateObservation

        rows = [CandidateObservation.model_validate_json(r.model_dump_json()) for r in observations]
        if (
            not required_gates
            or not objectives
            or any(d not in {"min", "max"} for d in objectives.values())
            or len({r.candidate_sha256 for r in rows}) != len(rows)
            or len({r.evidence_scope for r in rows}) != 1
            or len({r.provenance_sha256 for r in rows}) != 1
        ):
            raise ValueError("PARETO_COMPARISON_CONTEXT_INVALID")
        eligible, rejected, unknown = [], [], []
        for r in rows:
            if any(r.gates.get(g) is False for g in required_gates):
                rejected.append(r.candidate_sha256)
            elif any(r.gates.get(g) is not True for g in required_gates) or any(
                r.metrics.get(k) is None for k in objectives
            ):
                unknown.append(r.candidate_sha256)
            else:
                eligible.append(r)
        if eligible and any(r.units != eligible[0].units for r in eligible):
            raise ValueError("PARETO_UNITS_MISMATCH")

        def dominates(a, b):
            pairs = [(a.metrics[k], b.metrics[k], direction) for k, direction in objectives.items()]
            return all(x <= y if d == "min" else x >= y for x, y, d in pairs) and any(
                x < y if d == "min" else x > y for x, y, d in pairs
            )

        frontier = [
            r.candidate_sha256
            for r in eligible
            if not any(dominates(other, r) for other in eligible)
        ]
        return {
            "frontier": frontier,
            "rejected": rejected,
            "unknown": unknown,
            "eligible": [r.candidate_sha256 for r in eligible],
            "selection": "OFFLINE_UNIQUE_FRONTIER"
            if len(frontier) == 1
            else "HOLD_PARETO_TRADEOFF"
            if frontier
            else "BLOCKED",
            "optimization_verified": False,
            "execution_authority": False,
        }

    def __init__(self, *, require_resource_evidence: bool = False):
        if type(require_resource_evidence) is not bool:
            raise ValueError("INVALID_RESOURCE_EVALUATION_POLICY")
        self.require_resource_evidence = require_resource_evidence

    def compare_simulated(
        self,
        baseline: Sequence[BenchmarkResult],
        candidate: Sequence[BenchmarkResult],
        *,
        policy: ComparisonPolicy,
        limits: ResourceLimits,
        max_cpu_growth_fraction: float = 0,
        max_ram_growth_fraction: float = 0,
    ) -> "SimulatedComparison":
        """Use the same selection thresholds, with explicit mock resource/error guards."""
        from adaptive_agent_harness.contracts.mock_optimization import SimulatedComparison

        if any(
            not 0 <= value <= 10 for value in (max_cpu_growth_fraction, max_ram_growth_fraction)
        ):
            raise ValueError("INVALID_MOCK_RESOURCE_GROWTH_POLICY")
        result = BenchmarkComparisonEngine().compare_simulated(baseline, candidate, policy=policy)
        c, decision, reasons = result.comparison, result.decision, result.comparison.reasons
        if "CANDIDATE_FUNCTION_OR_QUALITY_FAILED" in reasons:
            return result
        if not c.comparable:
            return result.model_copy(update={"decision": "INCONCLUSIVE"})
        required = ("cpu_seconds", "peak_memory_bytes", "error_rate")
        if any(
            name not in c.baseline_statistics
            or name not in c.candidate_statistics
            or min(c.baseline_statistics[name].count, c.candidate_statistics[name].count)
            < policy.min_repetitions
            for name in required
        ):
            decision, reasons = (
                "INCONCLUSIVE",
                (*reasons, "MOCK_RESOURCE_OR_ERROR_EVIDENCE_UNKNOWN"),
            )
        else:
            b, a = c.baseline_statistics, c.candidate_statistics
            if limits.ram_bytes is None or limits.cpu_cores is None or "wall_clock" not in a:
                decision, reasons = "INCONCLUSIVE", (*reasons, "MOCK_RESOURCE_LIMIT_UNKNOWN")
            elif a["peak_memory_bytes"].maximum > limits.ram_bytes or _cpu_budget_exceeded(
                candidate, limits.cpu_cores
            ):
                decision, reasons = "MOCK_REJECTED", (*reasons, "MOCK_OBSERVED_RESOURCE_LIMIT")
            elif a["cpu_seconds"].mean > b["cpu_seconds"].mean * (1 + max_cpu_growth_fraction) or a[
                "peak_memory_bytes"
            ].maximum > b["peak_memory_bytes"].maximum * (1 + max_ram_growth_fraction):
                decision, reasons = "MOCK_REJECTED", (*reasons, "MOCK_RESOURCE_REGRESSION")
            elif a["error_rate"].mean > b["error_rate"].mean:
                decision, reasons = "MOCK_REJECTED", (*reasons, "MOCK_ERROR_RATE_REGRESSION")
        data = c.model_dump()
        data["reasons"] = tuple(dict.fromkeys(reasons))
        return SimulatedComparison(comparison=type(c).model_validate(data), decision=decision)

    def compare(
        self,
        baseline: Sequence[BaselineResult],
        candidate: Sequence[BaselineResult],
        *,
        policy: ComparisonPolicy,
    ) -> tuple[str, ExperimentComparison]:
        baseline = tuple(BaselineResult.model_validate_json(r.model_dump_json()) for r in baseline)
        candidate = tuple(
            BaselineResult.model_validate_json(r.model_dump_json()) for r in candidate
        )
        measured_base = [r for r in baseline if not r.benchmark.conditions.warmup]
        evaluated = []
        for result in candidate:
            b = next(
                (b for b in measured_base if signature(b.benchmark) == signature(result.benchmark)),
                None,
            )
            validation = result.benchmark.functional_validation
            if b is not None and self.complete(b) and self.complete(result):
                # Objective equality is scoped to this approved exact-output evaluator, not general quality.
                equal = (
                    result.runtime.stdout == b.runtime.stdout == b.plan.expected_stdout
                    and result.plan.expected_stdout == b.plan.expected_stdout
                )
                validation = validation.model_copy(
                    update={
                        "quality_degraded": known(
                            not equal,
                            "Measured complete exact-output equivalence v1",
                            EvidenceKind.MEASURED,
                        ),
                        "compared_to_benchmark_id": b.benchmark.benchmark_id,
                    }
                )
            benchmark = result.benchmark.model_copy(update={"functional_validation": validation})
            evaluated.append(benchmark)
        comparison = BenchmarkComparisonEngine().compare(
            [r.benchmark for r in baseline], evaluated, policy=policy
        )
        baseline_versions = {
            r.data_pipeline.version.version_id if r.data_pipeline else None for r in baseline
        }
        candidate_versions = {
            r.data_pipeline.version.version_id if r.data_pipeline else None for r in candidate
        }
        if not comparison.comparable or baseline_versions != candidate_versions:
            if baseline_versions != candidate_versions:
                comparison = comparison.model_copy(
                    update={
                        "comparable": False,
                        "decision": CandidateDecision.INCONCLUSIVE,
                        "reasons": (*comparison.reasons, "DATA_PIPELINE_VERSION_DIFFERS"),
                    }
                )
            return "INVALID", comparison
        if comparison.decision.value == "ACCEPTED":
            if self.require_resource_evidence and any(
                name not in group or group[name].count < policy.min_repetitions
                for group in (comparison.baseline_statistics, comparison.candidate_statistics)
                for name in ("cpu_seconds", "memory_peak")
            ):
                comparison = comparison.model_copy(
                    update={
                        "decision": CandidateDecision.INCONCLUSIVE,
                        "reasons": (
                            *comparison.reasons,
                            "FINAL_CPU_OR_LIFETIME_MEMORY_EVIDENCE_UNKNOWN",
                        ),
                    }
                )
                return "INCONCLUSIVE", comparison
            return "IMPROVED", comparison
        if comparison.decision.value == "REJECTED":
            return "REGRESSED", comparison
        return "INCONCLUSIVE", comparison

    @staticmethod
    def complete(result: BaselineResult) -> bool:
        r = result.runtime
        return (
            result.plan.expected_stdout is not None
            and r.execution_started
            and r.exit_code.value == 0
            and r.exit_code.evidence == EvidenceKind.MEASURED
            and r.logs_collected
            and not r.logs_truncated
            and not r.timed_out
            and r.error_code is None
            and r.cleanup_verified
            and not r.cleanup_errors
            and result.benchmark.functional_validation.status == "PASS"
        )
