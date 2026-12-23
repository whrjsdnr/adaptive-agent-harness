"""Pure evidence-driven hypotheses and allowlisted candidate planning."""

import hashlib
from collections.abc import Sequence
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from adaptive_agent_harness.contracts import (
    AdaptationCandidate,
    AgentProfile,
    AgentVersion,
    BenchmarkResult,
    ChangeScope,
    EvidenceKind,
    ExpectedEffect,
    HarnessSpecification,
    ResourceLimits,
    TargetProfile,
)
from adaptive_agent_harness.contracts.adaptation import (
    ConfigurationPatch,
    ExecutableCandidatePlan,
    NumericConfiguration,
)
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.campaign import AdaptationProblem, HarnessCandidate
from adaptive_agent_harness.contracts.data import DataPipelineSpecification
from adaptive_agent_harness.contracts.hardware_planning import (
    AdaptationReviewStep,
    HardwareHarnessPlan,
    PlanningField,
    StaticAdaptationPlan,
)
from adaptive_agent_harness.contracts.harness import ContainerHarnessSpecification
from adaptive_agent_harness.contracts.optimization import (
    BottleneckFinding,
    ComparisonPolicy,
    ExperimentBudget,
    ExperimentPlan,
    OptimizationHypothesis,
)
from adaptive_agent_harness.contracts.requirements import (
    RequirementAnalysis,
    requirement_analysis_for,
)
from adaptive_agent_harness.contracts.runtime import BaselinePlan
from adaptive_agent_harness.harness._utils import canonical_json

if TYPE_CHECKING:
    from adaptive_agent_harness.contracts.mock_optimization import MockCandidatePlan
    from adaptive_agent_harness.contracts.mock_workflow import MockWorkflowPlan


def validate_resource_patch(
    patch: ConfigurationPatch,
    limits: ResourceLimits | None,
    target: TargetProfile,
) -> None:
    """Shared target ceiling and stale-value check; grants no resource or runtime access."""
    patch = ConfigurationPatch.model_validate_json(patch.model_dump_json())
    if not patch.field.startswith("resource_limits."):
        raise ValueError("RESOURCE_PATCH_REQUIRED")
    field = patch.field.split(".")[1]
    capacity = getattr(target.hardware.resources, field).value
    simulated = getattr(target.simulated_limits, field) if target.simulated_limits else None
    if capacity is None:
        raise ValueError("TARGET_CAPACITY_UNKNOWN")
    if patch.after > min(v for v in (capacity, simulated) if v is not None):
        raise ValueError("TARGET_RESOURCE_LIMIT")
    if limits is None or getattr(limits, field) != patch.before:
        raise ValueError("STALE_PATCH")


def validate_patch(
    patch: ConfigurationPatch,
    spec: ContainerHarnessSpecification,
    plan: BaselinePlan,
    agent: AgentProfile,
    target: TargetProfile,
    *,
    buffer_records: int | None = None,
) -> None:
    patch = ConfigurationPatch.model_validate_json(patch.model_dump_json())
    if patch.field.startswith("resource_limits."):
        validate_resource_patch(patch, spec.resource_limits, target)
        return
    elif patch.field == "timeout_seconds":
        current = plan.timeout_seconds
        if patch.after > 86400:
            raise ValueError("TIMEOUT_LIMIT")
    elif patch.field == "limits.buffer_records":
        current = buffer_records
        if current is None or patch.after > 10000:
            raise ValueError("PIPELINE_BUFFER_UNSUPPORTED")
    else:
        cfg = patch.configuration
        index = cfg.argument_index
        if (
            index >= len(spec.argv)
            or spec.argv[index - 1] != cfg.name
            or not any(
                i.kind == "cli_option" and i.name == cfg.name
                for i in agent.configuration_interfaces
            )
            or (spec.data_requirement and spec.argv[index].startswith("/opt/data/"))
        ):
            raise ValueError("UNDECLARED_CONFIGURATION")
        try:
            current = float(spec.argv[index])
        except ValueError:
            raise ValueError("NON_NUMERIC_CONFIGURATION") from None
        if not cfg.minimum <= patch.before <= cfg.maximum:
            raise ValueError("CONFIGURATION_BOUNDS")
    if current != patch.before:
        raise ValueError("STALE_PATCH")


class HypothesisGenerator:
    def generate(
        self,
        baseline: BenchmarkResult,
        findings: Sequence[BottleneckFinding],
        spec: ContainerHarnessSpecification,
        runtime_plan: BaselinePlan,
        *,
        configurations: Sequence[NumericConfiguration] = (),
        buffer_records: int | None = None,
    ) -> tuple[tuple[OptimizationHypothesis, ConfigurationPatch], ...]:
        return self._generate(
            baseline,
            findings,
            spec,
            runtime_plan,
            configurations=configurations,
            buffer_records=buffer_records,
            evidence=EvidenceKind.MEASURED,
        )

    def generate_simulated(
        self,
        baseline: BenchmarkResult,
        findings: Sequence[BottleneckFinding],
        spec: HarnessSpecification,
        runtime_plan: BaselinePlan,
    ) -> tuple[tuple[OptimizationHypothesis, ConfigurationPatch], ...]:
        """Reuse operations with explicitly simulated evidence; no real executor approval."""
        return self._generate(
            baseline, findings, spec, runtime_plan, evidence=EvidenceKind.SIMULATED
        )

    def _generate(
        self,
        baseline,
        findings,
        spec,
        runtime_plan,
        *,
        configurations=(),
        buffer_records=None,
        evidence=EvidenceKind.MEASURED,
    ):
        baseline = BenchmarkResult.model_validate_json(baseline.model_dump_json())
        if baseline.execution_evidence != evidence or baseline.conditions.warmup:
            return ()  # UNKNOWN: no execution evidence, never fabricate a hypothesis.
        proposals = []
        seen = set()
        for finding in findings:
            finding = BottleneckFinding.model_validate_json(finding.model_dump_json())
            if baseline.run_id not in finding.evidence_run_ids:
                continue
            if evidence == EvidenceKind.SIMULATED and (
                not finding.observations
                or any(
                    m.evidence != evidence or m not in baseline.metrics
                    for m in finding.observations
                )
            ):
                continue
            operations = []
            if finding.kind == "OOM" and spec.resource_limits and spec.resource_limits.ram_bytes:
                operations.append(("resource_limits.ram_bytes", spec.resource_limits.ram_bytes))
            if (
                finding.kind == "CPU_PRESSURE"
                and spec.resource_limits
                and spec.resource_limits.cpu_cores
            ):
                operations.append(("resource_limits.cpu_cores", spec.resource_limits.cpu_cores))
            if finding.kind == "TIMEOUT":
                operations.append(("timeout_seconds", runtime_plan.timeout_seconds))
            if (
                finding.kind in ("DATA_DELAY", "QUEUE_PRESSURE", "LOW_THROUGHPUT")
                and buffer_records
            ):
                operations.append(("limits.buffer_records", buffer_records))
            patches = [ConfigurationPatch(field=f, before=v, after=v * 2) for f, v in operations]
            if finding.kind == "LATENCY":
                for cfg in configurations:
                    cfg = NumericConfiguration.model_validate_json(cfg.model_dump_json())
                    if cfg.argument_index < len(spec.argv):
                        try:
                            current = float(spec.argv[cfg.argument_index])
                        except ValueError:
                            continue
                        patches += [
                            ConfigurationPatch(
                                field="agent_argument", before=current, after=v, configuration=cfg
                            )
                            for v in cfg.alternatives
                            if v != current
                        ]
            for patch in patches:
                fingerprint = content_hash(patch.model_dump(mode="json"))
                if fingerprint in seen:
                    continue
                seen.add(fingerprint)
                scope = (
                    ChangeScope.DATA_PIPELINE
                    if patch.field.startswith("limits.")
                    else ChangeScope.AGENT_CONFIGURATION
                    if patch.configuration
                    else ChangeScope.HARNESS
                )
                proposals.append(
                    (
                        OptimizationHypothesis(
                            baseline_id=baseline.benchmark_id,
                            scope=scope,
                            reason=(
                                "SIMULATED fixture trial"
                                if evidence == EvidenceKind.SIMULATED
                                else "Controlled trial"
                            )
                            + f" prompted by observed {finding.kind}; causality unproven",
                            evidence_run_ids=finding.evidence_run_ids,
                            findings=(finding,),
                            changed_fields=(patch.field,),
                            expected_effects=(
                                ExpectedEffect(
                                    description="Potential benefit is unmeasured; compare identical evaluation and quality"
                                ),
                            ),
                        ),
                        patch,
                    )
                )
        return tuple(proposals)


class CandidatePlanner:
    def propose_io_adaptation(
        self,
        baseline: HarnessCandidate,
        profile,
        *,
        observed_pressure_seconds: float = 0,
        wait_context=None,
    ) -> tuple[HarnessCandidate, ...]:
        """Storage-informed Harness controls, including unsafe/unsupported hypotheses."""
        from adaptive_agent_harness.contracts.io_adaptation import IOStrategy, StorageProfile

        profile = StorageProfile.model_validate(profile)
        original = IOStrategy.from_controls(baseline.controls)
        required_wait = next(
            (w for w in (60, 120, 300) if w >= observed_pressure_seconds + 10), 300
        )
        changes = [
            {"chunk_bytes": 262144},
            {"hash_buffer_bytes": 262144},
            {"checkpoint_files": 32},
            {"checkpoint_files": 128},
            {"stream_bytes_per_second": 2097152},
            {"stream_bytes_per_second": 1048576},
            {"stream_bytes_per_second": 8388608},
            {"wait_seconds": 0, "pressure": "STRICT_2"},
            {"wait_seconds": 120},
            {"wait_seconds": 300},
            {"fsync": "CHECKPOINT_ONLY"},
            {"parallel_files": 2},
            {"resume": "HARDLINK"},
            {"resume": "REEXTRACT"},
            {"location": "WINDOWS_MOUNT_CANDIDATE"},
            {"pressure": "DURATION_2"},
            {"pressure": "HOST_AND_WORKER_2"},
            {"scheduling": "IDLE_SLOT"},
        ]
        if profile.identity.get("windows_mount") is False:
            changes.append(
                {
                    "chunk_bytes": 262144,
                    "hash_buffer_bytes": 262144,
                    "stream_bytes_per_second": 1048576,
                    "wait_seconds": required_wait,
                }
            )
            changes.append(
                {
                    "chunk_bytes": 262144,
                    "hash_buffer_bytes": 262144,
                    "stream_bytes_per_second": 2097152,
                    "wait_seconds": required_wait,
                }
            )
        if wait_context is not None and wait_context.materialization_trace:
            import math

            from adaptive_agent_harness.runtime.resource_reassessment import (
                observed_pause_accounting,
            )

            account = observed_pause_accounting(wait_context.samples)
            for rate in (1048576, 2097152, 4194304, 8388608):
                transfer = wait_context.payload_bytes / rate
                scaled = math.ceil(transfer * account["pause_to_active_ratio"] / 30) * 30
                for budget in (
                    120,
                    max(120, min(900, scaled)),
                    max(120, wait_context.maximum_seconds // 4),
                    max(120, wait_context.maximum_seconds // 2),
                ):
                    changes.append(
                        {
                            "pause_budget_seconds": budget,
                            "stream_bytes_per_second": rate,
                            "wait_seconds": required_wait,
                            "chunk_bytes": 262144,
                            "hash_buffer_bytes": 262144,
                        }
                    )
            if wait_context.terminal_pause_seconds is not None:
                # A longer wait is a separately approved review candidate, not a
                # claim that the censored recording eventually became healthy.
                minimum = math.ceil((wait_context.terminal_pause_seconds + 3) / 30) * 30
                existing = list(changes)
                for single in sorted({minimum, minimum + 30, 300}):
                    if not 60 < single <= 300:
                        continue
                    for patch in existing:
                        if "pause_budget_seconds" in patch:
                            changes.append({**patch, "single_pause_seconds": single})
        parent = content_hash(baseline.model_dump(mode="json"))
        result = []
        seen = set()
        for patch in changes:
            strategy = IOStrategy.model_validate({**original.model_dump(), **patch})
            if strategy == original or strategy.model_dump_json() in seen:
                continue
            seen.add(strategy.model_dump_json())
            data = baseline.model_dump(mode="json")
            data["controls"] = {
                k: v for k, v in data["controls"].items() if not k.startswith("io_")
            }
            data["controls"].update(strategy.controls())
            data["parent_sha256"] = parent
            data["specification"].update(
                parent_harness_id=str(baseline.specification.harness_id),
                harness_id=str(uuid5(NAMESPACE_URL, parent + strategy.model_dump_json())),
                version=baseline.specification.version + "-io",
            )
            data["binding"]["specification_sha256"] = content_hash(data["specification"])
            result.append(HarnessCandidate.model_validate(data))
        return tuple(result)

    def propose_harness_adaptation(
        self, baseline: HarnessCandidate, problem: AdaptationProblem
    ) -> tuple[HarnessCandidate, ...]:
        """Failure-directed allowlist. No Agent edits, policy relaxation, or execution."""
        from adaptive_agent_harness.contracts.campaign import AdaptationProblem, HarnessCandidate

        baseline = HarnessCandidate.model_validate_json(baseline.model_dump_json())
        problem = AdaptationProblem.model_validate_json(problem.model_dump_json())
        controls = {
            "BUFFER": "buffer",
            "BATCH": "batch",
            "CHECKPOINT": "checkpoint",
            "IO": "stream_rate",
            "QUEUE": "queue",
            "RUNTIME": "runtime",
            "DEPENDENCY": "dependencies",
            "TOPIC": "topic",
            "ABI": "base",
        }
        field = (
            "ram_bytes"
            if problem.kind == "MEMORY"
            else "cpu_cores"
            if problem.kind == "CPU"
            else controls[problem.kind]
        )
        spec = baseline.specification
        before = (
            getattr(spec.resource_limits, field)
            if problem.kind in {"MEMORY", "CPU"}
            else baseline.controls.get(field)
        )
        if before is None:
            return ()
        alternatives = (
            problem.alternatives
            if type(before) is str
            else (before * 2, before * 4)
            if problem.kind in {"MEMORY", "CPU"}
            else (max(1, before // 2),)
        )
        result = []
        for value in dict.fromkeys(alternatives):
            if value == before:
                continue
            data = baseline.model_dump(mode="json")
            if problem.kind in {"MEMORY", "CPU"}:
                data["specification"]["resource_limits"][field] = value
                data["binding"]["specification_sha256"] = content_hash(data["specification"])
            else:
                data["controls"][field] = value
            data["parent_sha256"] = content_hash(baseline.model_dump(mode="json"))
            data["specification"]["parent_harness_id"] = str(spec.harness_id)
            data["specification"]["harness_id"] = str(
                uuid5(NAMESPACE_URL, data["parent_sha256"] + field + str(value))
            )
            data["specification"]["version"] = spec.version + "-adapted"
            data["binding"]["specification_sha256"] = content_hash(data["specification"])
            result.append(HarnessCandidate.model_validate(data))
        return tuple(result)

    def plan_mock(
        self,
        hypothesis: OptimizationHypothesis,
        patch: ConfigurationPatch,
        *,
        baseline: BenchmarkResult,
        specification: HarnessSpecification,
        workflow_plan: "MockWorkflowPlan",
    ) -> "MockCandidatePlan":
        """Exact resource-only simulated plan, separate from executable candidate contracts."""
        from adaptive_agent_harness.contracts.mock_optimization import MockCandidatePlan
        from adaptive_agent_harness.contracts.mock_workflow import MockWorkflowPlan

        workflow_plan = MockWorkflowPlan.model_validate_json(workflow_plan.model_dump_json())
        hypothesis = OptimizationHypothesis.model_validate_json(hypothesis.model_dump_json())
        baseline = BenchmarkResult.model_validate_json(baseline.model_dump_json())
        specification = HarnessSpecification.model_validate_json(specification.model_dump_json())
        patch = ConfigurationPatch.model_validate_json(patch.model_dump_json())
        if patch.field not in ("resource_limits.cpu_cores", "resource_limits.ram_bytes"):
            raise ValueError("MOCK_LOOP_SUPPORTS_RESOURCE_PATCHES_ONLY")
        agent, target, context = workflow_plan.agent, workflow_plan.target, workflow_plan.context
        if (
            baseline.execution_evidence != "SIMULATED"
            or baseline.conditions.warmup
            or specification.argv != ("INERT_MOCK_ONLY",)
            or specification.environment_references
            or specification.base_image.value is not None
            or specification.agent_id != agent.agent_id
            or specification.target_id != target.target_id
            or specification.agent_source_sha256 != agent.source.content_sha256
            or baseline.agent_id != agent.agent_id
            or baseline.harness_id != specification.harness_id
            or baseline.harness_sha256 != content_hash(specification.model_dump(mode="json"))
            or baseline.agent_source_sha256 != agent.source.content_sha256
            or content_hash(baseline.target.model_dump(mode="json"))
            != content_hash(target.model_dump(mode="json"))
            or hypothesis.baseline_id != baseline.benchmark_id
            or hypothesis.evidence_run_ids != (baseline.run_id,)
            or any(
                m not in baseline.metrics or m.evidence != "SIMULATED"
                for f in hypothesis.findings
                for m in f.observations
            )
        ):
            raise ValueError("MOCK_BASELINE_CONTEXT_MISMATCH")
        validate_resource_patch(patch, specification.resource_limits, target)
        field = patch.field.split(".")[1]
        minimum = getattr(agent.requirements, "min_" + field).value
        if minimum is None or patch.after < minimum:
            raise ValueError("MOCK_AGENT_RESOURCE_MINIMUM")
        key = content_hash(
            {
                "parent": specification.model_dump(mode="json"),
                "patch": patch.model_dump(mode="json"),
                "requirements": context.requirement_report_sha256,
                "target": context.target_sha256,
            }
        )
        identifier = uuid5(NAMESPACE_URL, "mock-candidate:" + key)
        result_id = uuid5(identifier, "harness")
        changes = specification.resource_limits.model_dump()
        changes[field] = patch.after
        changed = HarnessSpecification.model_validate(
            {
                **specification.model_dump(),
                "parent_harness_id": specification.harness_id,
                "harness_id": result_id,
                "version": "mock-candidate-" + str(identifier),
                "resource_limits": ResourceLimits.model_validate(changes),
            }
        )
        hypothesis = hypothesis.model_copy(
            update={"hypothesis_id": uuid5(identifier, "hypothesis")}
        )
        return MockCandidatePlan(
            candidate=AdaptationCandidate(
                candidate_id=identifier,
                agent_id=agent.agent_id,
                agent_version=AgentVersion(
                    version_id=uuid5(identifier, "agent-version"),
                    content_sha256=agent.source.content_sha256,
                    original_sha256=agent.source.content_sha256,
                ),
                baseline_agent_sha256=agent.source.content_sha256,
                parent_harness_id=specification.harness_id,
                resulting_harness_id=result_id,
                scope=hypothesis.scope,
                changed_fields=(patch.field,),
                change_sha256=content_hash(patch.model_dump(mode="json")),
                reason=hypothesis.reason,
                evidence_run_ids=hypothesis.evidence_run_ids,
                expected_effects=hypothesis.expected_effects,
            ),
            hypothesis=hypothesis,
            patch=patch,
            specification=changed,
            parent_specification_sha256=content_hash(specification.model_dump(mode="json")),
            requirement_report_sha256=context.requirement_report_sha256,
            target_sha256=context.target_sha256,
            hardware_plan_sha256=content_hash(workflow_plan.hardware.model_dump(mode="json")),
            risks=("SIMULATED only; real quality, resource use and security remain unverified",),
            diff=f"{patch.field}: {patch.before} -> {patch.after}",
        )

    def plan_static_adaptation(
        self, agent: AgentProfile, target: TargetProfile, harness_plan: HardwareHarnessPlan
    ) -> StaticAdaptationPlan:
        """Review steps only. Never create a measured hypothesis or executable patch."""
        from adaptive_agent_harness.contracts import CompatibilityVerdict as V
        from adaptive_agent_harness.harness.generator import HarnessSpecificationGenerator

        HarnessSpecificationGenerator().validate_hardware_plan(agent, target, harness_plan)
        harness_plan = HardwareHarnessPlan.model_validate_json(harness_plan.model_dump_json())
        return StaticAdaptationPlan(
            harness_plan_sha256=content_hash(harness_plan.model_dump(mode="json")),
            steps=tuple(
                AdaptationReviewStep(
                    option=option,
                    scope="DATA_PIPELINE"
                    if option.field == PlanningField.CONNECTIONS
                    else "HARNESS",
                    disposition="UNSUPPORTED"
                    if option.verdict == V.UNSUPPORTED
                    else "NEEDS_INVESTIGATION"
                    if option.verdict == V.UNKNOWN
                    else "REVIEW",
                )
                for option in harness_plan.options
            ),
        )

    @staticmethod
    def requirement_analysis(agent: AgentProfile) -> RequirementAnalysis:
        """Static context only; never a substitute for measured baseline evidence."""
        return requirement_analysis_for(agent)

    def plan(
        self,
        hypothesis: OptimizationHypothesis,
        patch: ConfigurationPatch,
        *,
        baseline: BenchmarkResult,
        baseline_run_ids: tuple[UUID, ...],
        specification: ContainerHarnessSpecification,
        runtime_plan: BaselinePlan,
        agent: AgentProfile,
        target: TargetProfile,
        budget: ExperimentBudget,
        policy: ComparisonPolicy | None = None,
        repetitions: int = 3,
        warmups: int = 1,
        buffer_records: int | None = None,
        pipeline_specification: DataPipelineSpecification | None = None,
    ) -> ExecutableCandidatePlan:
        analysis = self.requirement_analysis(agent)
        baseline = BenchmarkResult.model_validate_json(baseline.model_dump_json())
        spec = ContainerHarnessSpecification.model_validate_json(specification.model_dump_json())
        if agent.requirement_analysis is not None and (
            "Requirement evidence STATIC_ONLY: " + content_hash(analysis.model_dump(mode="json"))
            not in spec.unknowns
        ):
            raise ValueError("REQUIREMENT_CONTEXT_MISMATCH")
        if (
            baseline.harness_id != spec.harness_id
            or baseline.harness_sha256
            != hashlib.sha256(canonical_json(spec.model_dump(mode="json"))).hexdigest()
            or baseline.agent_source_sha256 != agent.source.content_sha256
            or baseline.agent_id != agent.agent_id
            or baseline.target.target_id != target.target_id
        ):
            raise ValueError("BASELINE_CONTEXT_MISMATCH")
        validate_patch(patch, spec, runtime_plan, agent, target, buffer_records=buffer_records)
        if hypothesis.scope == ChangeScope.AGENT_CODE:
            raise ValueError("AGENT_CODE_UNSUPPORTED")
        if repetitions + warmups > 100 or budget.max_runs > 100 or budget.max_total_seconds > 86400:
            raise ValueError("EXPERIMENT_LIMIT")
        experiment = ExperimentPlan(
            hypothesis=hypothesis,
            baseline=baseline,
            baseline_run_ids=baseline_run_ids,
            comparison_policy=policy or ComparisonPolicy(),
            budget=budget,
            repetitions=repetitions,
            warmups=warmups,
            functional_criteria=("Approved evaluator passes every measured run",),
            quality_criteria=("Objective quality equivalence to the frozen baseline",),
        )
        candidate = AdaptationCandidate(
            agent_id=agent.agent_id,
            agent_version=AgentVersion(
                content_sha256=agent.source.content_sha256,
                original_sha256=agent.source.content_sha256,
            ),
            baseline_agent_sha256=agent.source.content_sha256,
            parent_harness_id=spec.harness_id,
            resulting_harness_id=uuid4(),
            scope=hypothesis.scope,
            changed_fields=(patch.field,),
            change_sha256=content_hash(patch.model_dump(mode="json")),
            reason=hypothesis.reason,
            evidence_run_ids=hypothesis.evidence_run_ids,
            expected_effects=hypothesis.expected_effects,
        )
        return ExecutableCandidatePlan(
            experiment=experiment,
            candidate=candidate,
            patch=patch,
            risks=(
                "Allocation can affect scheduling; runtime quality and resource observations required",
            ),
            diff=f"{patch.field}: {patch.before} -> {patch.after}",
            pipeline_specification=pipeline_specification,
        )
