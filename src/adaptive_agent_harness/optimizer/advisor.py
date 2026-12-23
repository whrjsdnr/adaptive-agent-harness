"""Optional LLM reasoning signals beside existing compatibility and measured evaluator logic."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from adaptive_agent_harness.analyzer.compatibility import CompatibilityEngine
from adaptive_agent_harness.contracts.adaptation import ConfigurationPatch
from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.decision_advisor import (
    AdvisorCandidate,
    AdvisorHardware,
    AdvisorInput,
)
from adaptive_agent_harness.contracts.profiles import (
    AgentProfile,
    ResourceLimits,
    TargetKind,
    TargetProfile,
)
from adaptive_agent_harness.optimizer.evaluator import ExperimentEvaluator
from adaptive_agent_harness.optimizer.planner import validate_resource_patch


def candidate_context(
    agent: AgentProfile,
    target: TargetProfile,
    candidates: Mapping[UUID, ResourceLimits],
    *,
    objective="UNKNOWN",
    benchmark=(),
    failures=(),
    task="CANDIDATE_PRIORITY",
) -> AdvisorInput:
    """Typed numeric summaries and hashes only. No Agent source, argv, env or raw logs."""
    agent = AgentProfile.model_validate_json(agent.model_dump_json())
    target = TargetProfile.model_validate_json(target.model_dump_json())
    items = []
    for candidate_id, resources in candidates.items():
        resources = ResourceLimits.model_validate_json(resources.model_dump_json())
        gate = "PASS"
        base = target.simulated_limits
        if base is None:
            cpu, ram = (
                target.hardware.resources.cpu_cores.value,
                target.hardware.resources.ram_bytes.value,
            )
            base = (
                ResourceLimits(cpu_cores=cpu, ram_bytes=ram)
                if cpu is not None or ram is not None
                else None
            )
        for field in ("cpu_cores", "ram_bytes"):
            before = getattr(base, field) if base else None
            after = getattr(resources, field)
            if before is None or after is None:
                if gate != "BLOCKED":
                    gate = "UNKNOWN"
            elif before != after:
                try:
                    validate_resource_patch(
                        ConfigurationPatch(
                            field="resource_limits." + field, before=before, after=after
                        ),
                        base,
                        target,
                    )
                except ValueError as error:
                    gate = (
                        "UNKNOWN"
                        if str(error) == "TARGET_CAPACITY_UNKNOWN" and gate != "BLOCKED"
                        else "BLOCKED"
                    )
        candidate_target = TargetProfile.model_validate_json(
            target.model_copy(
                update={"simulated_limits": resources, "kind": TargetKind.RESOURCE_SIMULATION}
            ).model_dump_json()
        )
        report = CompatibilityEngine().assess(agent, candidate_target)
        items.append(
            AdvisorCandidate(
                candidate_id=candidate_id,
                resources=resources,
                compatibility=report.verdict,
                resource_policy=gate,
                compatibility_sha256=content_hash(report.model_dump(mode="json")),
            )
        )
    return AdvisorInput(
        task=task,
        source_sha256=agent.source.content_sha256,
        target_sha256=content_hash(target.model_dump(mode="json")),
        hardware=AdvisorHardware(
            cpu_total=target.hardware.resources.cpu_cores.value,
            ram_total_bytes=target.hardware.resources.ram_bytes.value,
            gpu_present=target.hardware.gpu_present.value,
            budget=target.simulated_limits,
        ),
        candidates=tuple(items),
        objective=objective,
        benchmark=benchmark,
        failures=failures,
    )


def compare_with_advice(
    baseline: Sequence,
    candidate: Sequence,
    *,
    policy,
    context: AdvisorInput,
    advisor=None,
    evaluator: ExperimentEvaluator | None = None,
):
    """The existing evaluator's return is untouched; advisory scores never enter selection."""
    core_result = (evaluator or ExperimentEvaluator()).compare(baseline, candidate, policy=policy)
    return core_result, advisor.evaluate_candidates(context) if advisor is not None else None
