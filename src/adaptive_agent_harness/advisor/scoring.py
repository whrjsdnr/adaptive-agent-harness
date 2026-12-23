"""Purpose-bound scoring beside the existing Core, Worker and measured evaluator.

No candidate generation, selection, execution or authorization occurs here. Callers
supply existing Generator/Optimizer candidates. Reuse requires exact evidence.
"""

import statistics
from collections.abc import Mapping, Sequence
from threading import Lock
from uuid import UUID

from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash
from adaptive_agent_harness.contracts.decision_advisor import (
    AdvisorInput,
    AdvisorMetric,
    AdvisorRecord,
    HarnessCandidateProposals,
    HarnessScoringBinding,
    ScoringRequirements,
)
from adaptive_agent_harness.contracts.incubation import BenchmarkResult, HarnessSpecification
from adaptive_agent_harness.contracts.parallelism import Parallelism
from adaptive_agent_harness.contracts.profiles import AgentProfile, ResourceLimits, TargetProfile
from adaptive_agent_harness.optimizer.advisor import candidate_context

from .service import DecisionAdvisorService

# Explicit metric/unit mapping. Unsupported measurements stay out of the model input;
# their original BenchmarkResults remain intact and are bound by the baseline hash.
_METRICS = {
    "elapsed": ("wall_clock", "s"),
    "wall_clock": ("wall_clock", "s"),
    "cpu_seconds": ("cpu_seconds", "s"),
    "memory_peak": ("memory_peak", "bytes"),
    "peak_memory_bytes": ("peak_memory_bytes", "bytes"),
    "error_rate": ("error_rate", "fraction"),
    "cpu_utilization": ("cpu_utilization", "fraction"),
}


class ScoringBlocked(ValueError):
    status = "BLOCKED"
    new_connect_required = True

    def __init__(self, core_evidence):
        self.core_evidence = core_evidence
        super().__init__("SCORING_BLOCKED_NO_COMPATIBLE_CANDIDATES;NEW_CONNECT_REQUIRED")


class HarnessScoringAdvisor:
    def __init__(self, service: DecisionAdvisorService, *, session=None) -> None:
        self.service = service
        self.session = session
        self._attempted: set[str] = set()
        self._lock = Lock()

    def initial_context(
        self,
        hardware_profile: TargetProfile,
        agent_profile: AgentProfile,
        candidates: Mapping[UUID, ResourceLimits],
        *,
        objective="UNKNOWN",
    ) -> AdvisorInput:
        return self._context(hardware_profile, agent_profile, candidates, objective=objective)

    def adaptation_context(
        self,
        hardware_profile: TargetProfile,
        agent_profile: AgentProfile,
        baseline_metrics: Sequence[BenchmarkResult],
        candidates: Mapping[UUID, ResourceLimits],
        *,
        objective="UNKNOWN",
        baseline_harness: HarnessSpecification | None = None,
    ) -> AdvisorInput:
        if not baseline_metrics:
            raise ValueError("SCORING_MEASURED_BASELINE_REQUIRED")
        return self._context(
            hardware_profile,
            agent_profile,
            candidates,
            objective=objective,
            baseline_metrics=baseline_metrics,
            baseline_harness=baseline_harness,
        )

    def adaptation_fixture_context(
        self,
        hardware_profile,
        agent_profile,
        baseline_metrics,
        candidates,
        *,
        objective="UNKNOWN",
        baseline_resources=None,
    ) -> AdvisorInput:
        """Explicit synthetic benchmark path. Never accepted by a real Laya Worker."""
        cfg = self.service.configuration
        if cfg.backend != "MOCK" or cfg.mode != "ADVISORY" or not baseline_metrics:
            raise ValueError("SCORING_SYNTHETIC_REQUIRES_MOCK")
        return self._context(
            hardware_profile,
            agent_profile,
            candidates,
            objective=objective,
            baseline_metrics=baseline_metrics,
            simulated_fixture=True,
            fixture_baseline_resources=baseline_resources,
        )

    def _context(
        self,
        target,
        agent,
        candidates,
        *,
        objective,
        baseline_metrics=(),
        simulated_fixture=False,
        baseline_harness=None,
        fixture_baseline_resources=None,
    ):
        agent = AgentProfile.model_validate_json(agent.model_dump_json())
        target = TargetProfile.model_validate_json(target.model_dump_json())
        hardware_hash = content_hash(target.hardware.model_dump(mode="json"))
        expected_evidence = EvidenceKind.SIMULATED if simulated_fixture else EvidenceKind.MEASURED
        runs, metrics = [], []
        for item in baseline_metrics:
            run = BenchmarkResult.model_validate_json(item.model_dump_json())
            if (
                run.execution_evidence != expected_evidence
                or run.agent_id != agent.agent_id
                or run.agent_source_sha256 != agent.source.content_sha256
                or content_hash(run.target.hardware.model_dump(mode="json")) != hardware_hash
                or run.conditions.warmup
            ):
                raise ValueError("SCORING_BASELINE_EVIDENCE_MISMATCH")
            runs.append(run.model_dump(mode="json"))
            reference = content_hash(runs[-1])
            for metric in run.metrics:
                if metric.name not in _METRICS:
                    continue
                name, unit = _METRICS[metric.name]
                if metric.unit != unit or metric.evidence not in (
                    expected_evidence,
                    EvidenceKind.UNVERIFIED,
                ):
                    raise ValueError("SCORING_METRIC_EVIDENCE_INVALID")
                metrics.append(
                    AdvisorMetric(
                        name=name,
                        value=metric.value,
                        unit=unit,
                        evidence="UNKNOWN" if metric.value is None else expected_evidence.value,
                        reference_sha256=reference,
                    )
                )
        if len(metrics) > 32:
            groups = {}
            for metric in metrics:
                groups.setdefault((metric.name, metric.unit, metric.evidence), []).append(metric)
            metrics = [
                AdvisorMetric(
                    name=name,
                    unit=unit,
                    evidence=evidence,
                    value=statistics.median(m.value for m in group)
                    if evidence != "UNKNOWN"
                    else None,
                    reference_sha256=content_hash(runs),
                    **(
                        {
                            "aggregation": "MEDIAN",
                            "sample_count": len(group),
                            "sample_minimum": min(m.value for m in group),
                            "sample_maximum": max(m.value for m in group),
                        }
                        if evidence != "UNKNOWN"
                        else {}
                    ),
                )
                for (name, unit, evidence), group in sorted(groups.items())
            ]
        baseline_resources = None
        if baseline_harness is not None:
            baseline_harness = HarnessSpecification.model_validate_json(
                baseline_harness.model_dump_json()
            )
            if (
                baseline_harness.agent_id != agent.agent_id
                or baseline_harness.agent_source_sha256 != agent.source.content_sha256
                or baseline_harness.target_id != target.target_id
                or not runs
                or any(
                    content_hash(baseline_harness.model_dump(mode="json")) != r["harness_sha256"]
                    or str(baseline_harness.harness_id) != r["harness_id"]
                    for r in runs
                )
            ):
                raise ValueError("SCORING_BASELINE_HARNESS_MISMATCH")
            baseline_resources = baseline_harness.resource_limits
        if fixture_baseline_resources is not None:
            if not simulated_fixture or any(
                content_hash(fixture_baseline_resources.model_dump(mode="json"))
                != r["harness_sha256"]
                for r in runs
            ):
                raise ValueError("SCORING_FIXTURE_BASELINE_CONFIG_MISMATCH")
            baseline_resources = fixture_baseline_resources
        if len({r["benchmark_id"] for r in runs}) != len(runs):
            raise ValueError("SCORING_DUPLICATE_BASELINE")
        proposed = candidates if isinstance(candidates, HarnessCandidateProposals) else None
        if proposed is not None:
            proposed = HarnessCandidateProposals.model_validate_json(proposed.model_dump_json())
            if proposed.purpose != ("ADAPTATION" if runs else "INITIAL"):
                raise ValueError("SCORING_PROPOSAL_PURPOSE_MISMATCH")
            resources = {c.candidate_id: c.resources for c in proposed.candidates}
        else:
            resources = dict(candidates)
            if not 1 <= len(resources) <= 3 or len(
                {content_hash(r.model_dump(mode="json")) for r in resources.values()}
            ) != len(resources):
                raise ValueError("SCORING_DISTINCT_CANDIDATES_REQUIRED")
        context = candidate_context(
            agent, target, resources, objective=objective, benchmark=tuple(metrics)
        )
        if proposed is not None:
            runtime = {p.candidate_id: p.parallelism for p in proposed.candidates}
            context = context.model_copy(
                update={
                    "candidates": tuple(
                        c.model_copy(update={"parallelism": runtime[c.candidate_id]})
                        for c in context.candidates
                    )
                }
            )
        cfg = self.service.configuration
        if cfg.mode == "DISABLED":
            return context  # Legacy output and no adapter invocation.
        excluded = tuple(
            c for c in context.candidates if c.compatibility != "FIT" or c.resource_policy != "PASS"
        )
        eligible = tuple(c for c in context.candidates if c not in excluded)
        if not eligible:
            raise ScoringBlocked(context.candidates)
        proposed_hash = content_hash(
            proposed.model_dump(mode="json")
            if proposed is not None
            else [c.model_dump(mode="json") for c in context.candidates]
        )
        context = context.model_copy(update={"candidates": eligible})
        baseline_parallelism = None
        if runs and proposed is not None and any(c.parallelism for c in proposed.candidates):
            if baseline_harness is None:
                raise ValueError("SCORING_PARALLEL_BASELINE_RUNTIME_REQUIRED")
            argv = baseline_harness.argv
            if (
                len(argv) != 9
                or argv[1:6] != ("-I", "-S", "-B", "app.py", "--workers")
                or argv[7:] != ("--rounds", "1000")
                or argv[6] not in ("1", "2", "4")
            ):
                raise ValueError("SCORING_PARALLEL_BASELINE_RUNTIME_INVALID")
            baseline_parallelism = Parallelism(workers=int(argv[6]))
        binding = HarnessScoringBinding(
            baseline_parallelism=baseline_parallelism,
            purpose="ADAPTATION" if runs else "INITIAL",
            requirements=ScoringRequirements(
                min_cpu_cores=agent.requirements.min_cpu_cores.value,
                min_ram_bytes=agent.requirements.min_ram_bytes.value,
                gpu_required=agent.requirements.gpu_required.value,
                cuda_required=agent.requirements.cuda_required.value,
            ),
            candidate_details=tuple(
                c
                for c in proposed.candidates
                if c.candidate_id in {v.candidate_id for v in eligible}
            )
            if proposed is not None
            else (),
            baseline_resources=baseline_resources,
            baseline_harness_sha256=tuple(dict.fromkeys(r["harness_sha256"] for r in runs)),
            hardware_sha256=hardware_hash,
            proposed_set_sha256=proposed_hash,
            excluded_candidates=excluded,
            python_file_count=len(agent.python_files),
            dependency_count=len(agent.dependencies),
            gpu_required=agent.requirements.gpu_required.value,
            agent_sha256=content_hash(agent.model_dump(mode="json")),
            candidate_set_sha256=content_hash(
                [c.model_dump(mode="json") for c in context.candidates]
            ),
            benchmark_evidence=expected_evidence.value,
            benchmark_sha256=content_hash(runs) if runs else None,
            metric_summary_sha256=content_hash([m.model_dump(mode="json") for m in metrics]),
            model=cfg.model,
            scoring_policy_sha256=cfg.reviewed_policy_sha256,
        )
        return AdvisorInput.model_validate({**context.model_dump(mode="json"), "scoring": binding})

    def evaluate(self, context: AdvisorInput) -> AdvisorRecord:
        context = AdvisorInput.model_validate_json(context.model_dump_json())
        if self.service.configuration.mode == "DISABLED":
            return self.service.evaluate_candidates(context)
        if context.scoring is None:
            raise ValueError("SCORING_PURPOSE_REQUIRED")
        if not self._lock.acquire(blocking=False):
            raise ValueError("SCORING_BUSY")
        try:
            prior = self.session.state.advisor_records if self.session is not None else ()
            if context.digest in self._attempted or any(
                r.input_sha256 == context.digest for r in prior
            ):
                raise ValueError("SCORING_DUPLICATE_REQUEST")
            self._attempted.add(context.digest)  # Includes failed attempts: no automatic retry.
            record = self.service.evaluate_candidates(context)
            if self.session is not None:
                self.session.record_advice(record)  # Existing transactional SQLite/Audit.
            return record
        finally:
            self._lock.release()

    def restore(self, record: AdvisorRecord, current_context: AdvisorInput) -> AdvisorRecord:
        current_context = AdvisorInput.model_validate_json(current_context.model_dump_json())
        record = self.service.restore(record)
        if record.input_sha256 != current_context.digest:
            raise ValueError("SCORING_CONTEXT_CHANGED")
        return record

    def score_initial_harness(self, hardware_profile, agent_profile, candidates, **options):
        return self.evaluate(
            self.initial_context(hardware_profile, agent_profile, candidates, **options)
        )

    def score_adaptation_candidates(
        self,
        hardware_profile,
        agent_profile,
        baseline_metrics,
        candidates,
        **options,
    ):
        return self.evaluate(
            self.adaptation_context(
                hardware_profile,
                agent_profile,
                baseline_metrics,
                candidates,
                **options,
            )
        )


def proposal_schema(purpose):
    """Wire schema without Pydantic metadata/defaults; exactly one separately approved request."""
    if purpose not in ("INITIAL", "ADAPTATION"):
        raise ValueError("SCORING_PURPOSE_INVALID")
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "purpose": {"type": "string", "enum": [purpose]},
            "desired_count": {"type": "integer", "enum": [3]},
            "candidates": {
                "type": "array",
                "minItems": 1,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "candidate_id": {"type": "string"},
                        "resources": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "cpu_cores": {"type": "number", "minimum": 0},
                                "ram_bytes": {"type": "integer", "minimum": 1},
                            },
                            "required": ["cpu_cores", "ram_bytes"],
                        },
                        "design_purpose": {
                            "type": "string",
                            "enum": [
                                "LOW_MEMORY",
                                "LOW_LATENCY",
                                "BALANCED",
                                "RELIABILITY",
                                "CPU_EFFICIENCY",
                            ],
                        },
                        "change_scope": {"type": "string", "enum": ["HARNESS_RESOURCE_LIMITS"]},
                    },
                    "required": ["candidate_id", "resources", "design_purpose", "change_scope"],
                },
            },
        },
        "required": ["purpose", "desired_count", "candidates"],
    }
