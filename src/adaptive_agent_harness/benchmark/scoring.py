"""Purpose-bound fixtures and offline comparison, reusing Core and advisory services."""

from uuid import NAMESPACE_URL, uuid5

from adaptive_agent_harness.advisor.adapters import MOCK_MODEL, MockAdapter
from adaptive_agent_harness.advisor.scoring import HarnessScoringAdvisor
from adaptive_agent_harness.advisor.service import DecisionAdvisorService, policy_hash
from adaptive_agent_harness.contracts.adaptation import ConfigurationPatch
from adaptive_agent_harness.contracts.base import EvidenceKind, content_hash, known
from adaptive_agent_harness.contracts.decision_advisor import AdvisorConfiguration
from adaptive_agent_harness.contracts.incubation import (
    BenchmarkResult,
    ExperimentConditions,
    Metric,
)
from adaptive_agent_harness.contracts.profiles import (
    AgentProfile,
    AgentSource,
    DeploymentCapabilities,
    ExecutionMode,
    HardwareInfo,
    HostProfile,
    OperationalRequirements,
    PlatformInfo,
    ResourceCapacity,
    ResourceLimits,
    RuntimeInfo,
    TargetProfile,
)
from adaptive_agent_harness.contracts.scoring_benchmark import (
    ScoringBenchmarkCandidate,
    ScoringBenchmarkCase,
    ScoringBenchmarkObservation,
    ScoringBenchmarkPreparation,
    ScoringExclusion,
)
from adaptive_agent_harness.optimizer.advisor import candidate_context
from adaptive_agent_harness.optimizer.planner import validate_resource_patch


def _id(name):
    return uuid5(NAMESPACE_URL, "AAH_PHASE10C_SYNTHETIC_V1/" + name)


def benchmark_fixture(purpose: str) -> ScoringBenchmarkCase:
    if purpose not in ("INITIAL", "ADAPTATION"):
        raise ValueError("BENCHMARK_PURPOSE_INVALID")

    def declared(v):
        return known(v, "Phase 10C synthetic declaration", EvidenceKind.DECLARED)

    target = TargetProfile(
        target_id=_id("target"),
        name="synthetic CPU 4/RAM 4GiB",
        hardware=HardwareInfo(
            platform=PlatformInfo(os=declared("Linux"), architecture=declared("x86_64")),
            resources=ResourceCapacity(cpu_cores=declared(4), ram_bytes=declared(4 * 1024**3)),
            gpu_present=declared(False),
        ),
        runtimes=(
            RuntimeInfo(name="python", version=declared("3.12.14"), available=declared(True)),
        ),
        deployment=DeploymentCapabilities(python=declared(True)),
    )
    agent = AgentProfile(
        agent_id=_id("agent"),
        project_name=declared("synthetic CPU video analysis"),
        source=AgentSource(
            root="/synthetic/phase10c/video-agent",
            content_sha256=content_hash({"synthetic_agent": "CPU_VIDEO_ANALYSIS_V1"}),
            file_hashes={},
        ),
        requirements=OperationalRequirements(
            os=declared("Linux"),
            architecture=declared("x86_64"),
            python_specifier=declared(">=3.12,<3.13"),
            min_cpu_cores=declared(1),
            min_ram_bytes=declared(1024**3),
            gpu_required=declared(False),
            cuda_required=declared(False),
            execution_mode=declared(ExecutionMode.PYTHON),
        ),
    )
    baseline_resources = ResourceLimits(cpu_cores=2, ram_bytes=2 * 1024**3)
    candidates = []
    options = (
        [
            ("A", 1, 1, "LOW_MEMORY", "INITIAL"),
            ("B", 2, 2, "BALANCED", "INITIAL"),
            ("C", 3, 3, "LOW_LATENCY", "INITIAL"),
        ]
        if purpose == "INITIAL"
        else [
            ("M1", 3, 2, "CPU_EFFICIENCY", "resource_limits.cpu_cores"),
            ("M2", 2, 3, "LOW_MEMORY", "resource_limits.ram_bytes"),
            ("M3", 2, 2, "LOW_LATENCY", "worker_count"),
        ]
    )
    for label, cpu, ram, design, field in options:
        candidates.append(
            ScoringBenchmarkCandidate(
                candidate_id=_id(label),
                label=label,
                resources=ResourceLimits(cpu_cores=cpu, ram_bytes=ram * 1024**3),
                design_purpose=design,
                change_field=field,
                worker_count=2 if field == "worker_count" else None,
            )
        )
    baseline = None
    if purpose == "ADAPTATION":
        run = _id("baseline-run")
        baseline = BenchmarkResult(
            benchmark_id=_id("baseline"),
            run_id=run,
            agent_id=agent.agent_id,
            agent_source_sha256=agent.source.content_sha256,
            harness_id=_id("baseline-harness"),
            harness_sha256=content_hash(baseline_resources.model_dump(mode="json")),
            host=HostProfile(host_id=_id("unmeasured-host"), hardware=HardwareInfo()),
            target=target,
            conditions=ExperimentConditions(
                input_sha256=content_hash({"workload": "synthetic-video-v1"}),
                evaluator_sha256=content_hash({"rubric": "phase10c-v1"}),
                seed=10,
                repetition=1,
                execution_mode=ExecutionMode.PYTHON,
            ),
            execution_evidence=EvidenceKind.SIMULATED,
            metrics=tuple(
                Metric(
                    name=name,
                    value=value,
                    unit=unit,
                    evidence=EvidenceKind.SIMULATED,
                    source="Phase 10C synthetic bottleneck; never actual measurements",
                    run_id=run,
                )
                for name, value, unit in [
                    ("cpu_utilization", 0.95, "fraction"),
                    ("memory_peak", int(1.4 * 1024**3), "bytes"),
                    ("wall_clock", 1.2, "s"),
                ]
            ),
        )
    return ScoringBenchmarkCase(
        purpose=purpose,
        agent=agent,
        target=target,
        baseline_resources=baseline_resources,
        baseline=baseline,
        latency_target_seconds=1.0 if baseline else None,
        candidates=tuple(candidates),
    )


def mock_configuration():
    return AdvisorConfiguration(
        mode="ADVISORY", backend="MOCK", model=MOCK_MODEL, reviewed_policy_sha256=policy_hash()
    )


def prepare_benchmark(case: ScoringBenchmarkCase) -> ScoringBenchmarkPreparation:
    case = ScoringBenchmarkCase.model_validate_json(case.model_dump_json())
    core = candidate_context(
        case.agent, case.target, {c.candidate_id: c.resources for c in case.candidates}
    )
    eligible = {}
    exclusions = []
    constrained = []
    for candidate, verdict in zip(case.candidates, core.candidates, strict=True):
        reason = None
        if candidate.change_field == "worker_count":
            # No approved argv slot/configuration schema exists. Do not score an unchanged-resource proxy.
            reason = "WORKER_CONFIGURATION_INTERFACE_UNKNOWN"
            verdict = verdict.model_copy(update={"resource_policy": "UNKNOWN"})
        elif candidate.change_field != "INITIAL":
            field = candidate.change_field.split(".")[-1]
            patch = ConfigurationPatch(
                field=candidate.change_field,
                before=getattr(case.baseline_resources, field),
                after=getattr(candidate.resources, field),
            )
            try:
                validate_resource_patch(patch, case.baseline_resources, case.target)
            except ValueError:
                reason = "RESOURCE_POLICY_NOT_PASS"
                verdict = verdict.model_copy(update={"resource_policy": "BLOCKED"})
        if reason is None:
            reason = (
                "CORE_NOT_FIT"
                if verdict.compatibility != "FIT"
                else ("RESOURCE_POLICY_NOT_PASS" if verdict.resource_policy != "PASS" else None)
            )
        if reason:
            exclusions.append(ScoringExclusion(candidate_id=candidate.candidate_id, reason=reason))
        else:
            eligible[candidate.candidate_id] = candidate.resources
        constrained.append(verdict)
    context = None
    if eligible:
        scorer = HarnessScoringAdvisor(DecisionAdvisorService(mock_configuration()))
        context = (
            scorer.initial_context(case.target, case.agent, eligible)
            if case.purpose == "INITIAL"
            else scorer.adaptation_fixture_context(
                case.target,
                case.agent,
                (case.baseline,),
                eligible,
                objective="CPU",
                baseline_resources=case.baseline_resources,
            )
        )
    return ScoringBenchmarkPreparation(
        case_sha256=case.digest,
        candidate_set_sha256=content_hash([c.model_dump(mode="json") for c in context.candidates])
        if context
        else content_hash([]),
        core_candidates=tuple(constrained),
        exclusions=tuple(exclusions),
        context=context,
        status="MOCK_READY" if context else "BLOCKED",
    )


def offline_comparison(case: ScoringBenchmarkCase):
    prepared = prepare_benchmark(case)
    if prepared.context is None:
        raise ValueError("BENCHMARK_ALL_CANDIDATES_BLOCKED;NEW_CONNECT_REQUIRED")
    record = HarnessScoringAdvisor(
        DecisionAdvisorService(mock_configuration(), adapter=MockAdapter())
    ).evaluate(prepared.context)
    return prepared, tuple(
        ScoringBenchmarkObservation(
            variant=variant,
            status=status,
            case_sha256=case.digest,
            candidate_set_sha256=prepared.candidate_set_sha256,
            record=record if variant == "B_OPENAI_MOCK_CORE" else None,
        )
        for variant, status in [
            ("A_OPENAI_CORE", "OFFLINE_CORE_ONLY"),
            ("B_OPENAI_MOCK_CORE", "MOCK_VERIFIED"),
            ("C_OPENAI_LAYA_CORE", "NOT_RUN"),
        ]
    )


def validate_comparison(observations):
    """Comparable inputs are required; missing real quality/performance stays UNKNOWN."""
    if len(observations) != 3 or {o.variant for o in observations} != {
        "A_OPENAI_CORE",
        "B_OPENAI_MOCK_CORE",
        "C_OPENAI_LAYA_CORE",
    }:
        raise ValueError("BENCHMARK_COMPARISON_VARIANTS_INVALID")
    observations = tuple(
        ScoringBenchmarkObservation.model_validate_json(o.model_dump_json()) for o in observations
    )
    if len({(o.case_sha256, o.candidate_set_sha256) for o in observations}) != 1:
        raise ValueError("BENCHMARK_COMPARISON_SET_CHANGED")
    return {
        "input_comparable": True,
        "recommendation_quality": "UNKNOWN",
        "measured_improvement": "UNKNOWN",
        "default_advisor_enabled": False,
    }


def recommendation_metrics(preparation: ScoringBenchmarkPreparation, candidate_id):
    preparation = ScoringBenchmarkPreparation.model_validate_json(preparation.model_dump_json())
    if candidate_id is None:
        return {"compatibility_violation_rate": None, "recommendation_accuracy": None}
    matched = next((c for c in preparation.core_candidates if c.candidate_id == candidate_id), None)
    if matched is None:
        raise ValueError("BENCHMARK_UNKNOWN_RECOMMENDATION")
    return {
        "compatibility_violation_rate": 0.0
        if matched.compatibility == "FIT" and matched.resource_policy == "PASS"
        else 1.0,
        "recommendation_accuracy": None,
    }
