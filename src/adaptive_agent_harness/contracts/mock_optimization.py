"""Bounded simulated experiments, never measured acceptance or execution approval."""

import hashlib
from decimal import Decimal
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, model_validator

from .adaptation import AdaptationBudget, ConfigurationPatch
from .base import SHA256, Contract, Text, content_hash
from .incubation import AdaptationCandidate, BenchmarkResult, HarnessSpecification
from .mock_workflow import MockWorkflowPlan, fingerprint
from .optimization import ComparisonPolicy, ExperimentComparison, OptimizationHypothesis
from .profiles import ResourceLimits


def mock_patch_key(patch: ConfigurationPatch) -> str:
    """CPU numeric equivalence; retain exact integer byte counts for memory patches."""
    data = patch.model_dump(mode="json")
    if patch.field == "resource_limits.cpu_cores":
        data.update(before=float(patch.before), after=float(patch.after))
    return content_hash(data)


class SimulatedComparison(Contract):
    comparison: ExperimentComparison
    decision: Literal["MOCK_ACCEPTED", "MOCK_REJECTED", "INCONCLUSIVE"]
    evidence: Literal["SIMULATED"] = "SIMULATED"
    real_execution_authorized: Literal[False] = False

    @model_validator(mode="after")
    def separate_acceptance(self) -> Self:
        c = self.comparison
        if c.decision != "INCONCLUSIVE":
            raise ValueError("MOCK_COMPARISON_CANNOT_AUTHORIZE_ACTUAL_ACCEPTANCE")
        if any(
            f.evidence not in ("SIMULATED", "UNVERIFIED")
            for f in (
                c.quality_preserved,
                c.improvement_fraction,
                c.baseline_success_rate,
                c.candidate_success_rate,
            )
        ):
            raise ValueError("MOCK_COMPARISON_EVIDENCE_MISMATCH")
        if self.decision == "MOCK_ACCEPTED" and (
            not c.comparable
            or c.quality_preserved.value is not True
            or c.quality_preserved.evidence != "SIMULATED"
            or c.improvement_fraction.value is None
            or c.improvement_fraction.evidence != "SIMULATED"
            or c.improvement_fraction.value < c.policy.min_improvement_fraction
        ):
            raise ValueError("MOCK_ACCEPTANCE_REQUIRES_SIMULATED_COMPARISON")
        return self


class MockBenchmarkSample(Contract):
    wall_seconds: float | None = Field(default=None, ge=0, le=86400)
    cpu_seconds: float | None = Field(default=None, ge=0)
    cpu_percent: float | None = Field(default=None, ge=0)
    peak_ram_bytes: int | None = Field(default=None, ge=0, strict=True)
    error_rate: float | None = Field(default=None, ge=0, le=1)
    functional_status: Literal["PASS", "FAIL", "UNKNOWN"] = "UNKNOWN"
    quality_preserved: StrictBool | None = None
    warmup: StrictBool = False
    evidence: Literal["SIMULATED"] = "SIMULATED"


class MockTrialFixture(Contract):
    patch: ConfigurationPatch
    samples: tuple[MockBenchmarkSample, ...] = Field(default=(), max_length=16)
    safety: Literal["PASS", "DENY", "UNKNOWN"] = "UNKNOWN"
    evidence: Literal["SIMULATED"] = "SIMULATED"

    @model_validator(mode="after")
    def resource_changes_only(self) -> Self:
        if self.patch.field not in ("resource_limits.cpu_cores", "resource_limits.ram_bytes"):
            raise ValueError("MOCK_LOOP_SUPPORTS_RESOURCE_PATCHES_ONLY")
        return self


class MockOptimizationRequest(Contract):
    plan: MockWorkflowPlan
    baseline_limits: ResourceLimits
    baseline_samples: tuple[MockBenchmarkSample, ...] = Field(min_length=1, max_length=16)
    trials: tuple[MockTrialFixture, ...] = Field(default=(), max_length=64)
    policy: ComparisonPolicy = Field(default_factory=ComparisonPolicy)
    budget: AdaptationBudget = Field(default_factory=AdaptationBudget)
    max_iterations: int = Field(default=5, ge=1, le=20, strict=True)
    max_cpu_growth_fraction: float = Field(default=0, ge=0, le=10)
    max_ram_growth_fraction: float = Field(default=0, ge=0, le=10)
    input_sha256: SHA256
    evaluator_sha256: SHA256
    environment_sha256: SHA256
    host_id: UUID = Field(default_factory=uuid4)
    evidence: Literal["SIMULATED"] = "SIMULATED"
    real_execution_authorized: Literal[False] = False

    @model_validator(mode="after")
    def bounded(self) -> Self:
        keys = [mock_patch_key(t.patch) for t in self.trials]
        if len(set(keys)) != len(keys):
            raise ValueError("DUPLICATE_MOCK_TRIAL_FIXTURE")
        if self.policy.min_repetitions > 16:
            raise ValueError("MOCK_REPETITION_LIMIT")
        return self

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class MockCandidatePlan(Contract):
    candidate: AdaptationCandidate
    hypothesis: OptimizationHypothesis
    patch: ConfigurationPatch
    specification: HarnessSpecification
    parent_specification_sha256: SHA256
    requirement_report_sha256: SHA256
    target_sha256: SHA256
    hardware_plan_sha256: SHA256
    risks: tuple[Text, ...] = Field(min_length=1)
    diff: Text
    evidence: Literal["SIMULATED"] = "SIMULATED"
    real_execution_authorized: Literal[False] = False

    @model_validator(mode="after")
    def linked(self) -> Self:
        c, s, h = self.candidate, self.specification, self.hypothesis
        if c.decision != "UNVALIDATED" or c.validation is not None:
            raise ValueError("MOCK_CANDIDATE_CANNOT_CARRY_ACTUAL_ACCEPTANCE")
        if (c.resulting_harness_id, c.agent_id, c.baseline_agent_sha256) != (
            s.harness_id,
            s.agent_id,
            s.agent_source_sha256,
        ) or s.parent_harness_id != c.parent_harness_id:
            raise ValueError("MOCK_CANDIDATE_SPECIFICATION_MISMATCH")
        if (
            c.changed_fields != (self.patch.field,)
            or h.changed_fields != c.changed_fields
            or c.change_sha256 != content_hash(self.patch.model_dump(mode="json"))
            or c.scope != "HARNESS"
            or h.scope != "HARNESS"
        ):
            raise ValueError("MOCK_CANDIDATE_PATCH_MISMATCH")
        if self.diff != f"{self.patch.field}: {self.patch.before} -> {self.patch.after}":
            raise ValueError("MOCK_CANDIDATE_DIFF_MISMATCH")
        return self


class MockCandidateOutcome(Contract):
    iteration: int = Field(ge=1, le=20, strict=True)
    plan: MockCandidatePlan
    benchmarks: tuple[BenchmarkResult, ...] = Field(default=(), max_length=16)
    comparison: SimulatedComparison | None = None
    safety: Literal["PASS", "DENY", "UNKNOWN"]
    decision: Literal["MOCK_ACCEPTED", "MOCK_REJECTED", "INCONCLUSIVE", "INVALID"]
    reasons: tuple[Text, ...] = Field(min_length=1)
    evidence: Literal["SIMULATED"] = "SIMULATED"

    @model_validator(mode="after")
    def honest(self) -> Self:
        c, spec = self.plan.candidate, self.plan.specification
        if any(
            b.execution_evidence != "SIMULATED"
            or b.agent_id != c.agent_id
            or b.agent_source_sha256 != c.baseline_agent_sha256
            or b.harness_id != spec.harness_id
            or b.harness_sha256 != content_hash(spec.model_dump(mode="json"))
            or any(m.evidence not in ("SIMULATED", "UNVERIFIED") for m in b.metrics)
            for b in self.benchmarks
        ):
            raise ValueError("MOCK_OUTCOME_EVIDENCE_MISMATCH")
        if self.decision == "MOCK_ACCEPTED" and (
            self.safety != "PASS"
            or self.comparison is None
            or self.comparison.decision != "MOCK_ACCEPTED"
            or not self.benchmarks
        ):
            raise ValueError("MOCK_SELECTION_REQUIRES_SAFE_COMPARISON")
        if self.comparison and set(self.comparison.comparison.candidate_ids) != {
            b.benchmark_id for b in self.benchmarks if not b.conditions.warmup
        }:
            raise ValueError("MOCK_COMPARISON_RUN_MISMATCH")
        return self


class MockPlanningRejection(Contract):
    effective_configuration_sha256: SHA256
    patch: ConfigurationPatch
    reason: Literal[
        "TARGET_RESOURCE_LIMIT",
        "TARGET_CAPACITY_UNKNOWN",
        "STALE_PATCH",
        "MOCK_AGENT_RESOURCE_MINIMUM",
    ]
    evidence: Literal["SIMULATED"] = "SIMULATED"


class MockOptimizationResult(Contract):
    session_id: UUID
    request: MockOptimizationRequest
    baseline_specification: HarnessSpecification
    baseline: tuple[BenchmarkResult, ...] = Field(max_length=16)
    outcomes: tuple[MockCandidateOutcome, ...] = Field(max_length=20)
    planning_rejections: tuple[MockPlanningRejection, ...] = Field(default=(), max_length=64)
    selected_candidate_id: UUID | None = None
    final_specification: HarnessSpecification
    final_plan: MockWorkflowPlan
    used_runs: int = Field(ge=0, le=100, strict=True)
    iterations: int = Field(ge=0, le=20, strict=True)
    elapsed_simulated_seconds: float | None = Field(default=None, ge=0)
    stop_reason: Text
    evidence: Literal["SIMULATED"] = "SIMULATED"
    verification_status: Literal["UNKNOWN"] = "UNKNOWN"
    automatically_deployed: Literal[False] = False
    real_execution_authorized: Literal[False] = False

    @model_validator(mode="after")
    def protect_baseline(self) -> Self:
        request, spec, c = self.request, self.baseline_specification, self.request.plan.context
        if (
            fingerprint(self.final_plan.agent) != fingerprint(request.plan.agent)
            or fingerprint(self.final_plan.target) != fingerprint(request.plan.target)
            or fingerprint(self.final_plan.hardware) != fingerprint(request.plan.hardware)
            or fingerprint(self.final_plan.connections) != fingerprint(request.plan.connections)
        ):
            raise ValueError("MOCK_FINAL_CONTEXT_MISMATCH")
        if (
            (spec.harness_id, spec.agent_id, spec.target_id, spec.agent_source_sha256)
            != (c.harness_id, c.agent_id, c.target_id, c.source_sha256)
            or spec.argv != ("INERT_MOCK_ONLY",)
            or spec.environment_references
            or spec.base_image.value is not None
            or (
                spec.resource_limits is None
                or fingerprint(spec.resource_limits) != fingerprint(request.baseline_limits)
            )
        ):
            raise ValueError("MOCK_BASELINE_SPECIFICATION_MISMATCH")
        all_results = self.baseline + tuple(b for o in self.outcomes for b in o.benchmarks)
        if len({b.run_id for b in all_results}) != len(all_results) or len(
            {b.benchmark_id for b in all_results}
        ) != len(all_results):
            raise ValueError("DUPLICATE_MOCK_BENCHMARK_IDENTITY")
        for b in all_results:
            if (
                (
                    b.agent_id,
                    b.agent_source_sha256,
                    fingerprint(b.target),
                    b.conditions.input_sha256,
                    b.conditions.evaluator_sha256,
                    b.conditions.environment_sha256,
                )
                != (
                    c.agent_id,
                    c.source_sha256,
                    c.target_sha256,
                    request.input_sha256,
                    request.evaluator_sha256,
                    request.environment_sha256,
                )
                or b.execution_evidence != "SIMULATED"
                or any(m.evidence not in ("SIMULATED", "UNVERIFIED") for m in b.metrics)
            ):
                raise ValueError("MOCK_BENCHMARK_CONTEXT_MISMATCH")
        if any(
            (b.harness_id, b.harness_sha256) != (spec.harness_id, fingerprint(spec))
            for b in self.baseline
        ):
            raise ValueError("MOCK_BASELINE_HARNESS_MISMATCH")
        costs = [
            next((m.value for m in b.metrics if m.name == "wall_clock"), None) for b in all_results
        ]
        elapsed = (
            None
            if any(v is None for v in costs)
            else float(sum((Decimal(str(v)) for v in costs), Decimal(0)))
        )
        if elapsed != self.elapsed_simulated_seconds or (
            elapsed is not None and elapsed > request.budget.max_total_seconds
        ):
            raise ValueError("MOCK_TIME_BUDGET_MISMATCH")
        parent = spec
        seen = {fingerprint(spec.resource_limits)}
        baseline_ids = {b.benchmark_id for b in self.baseline if not b.conditions.warmup}
        for outcome in self.outcomes:
            p = outcome.plan
            if (p.requirement_report_sha256, p.target_sha256, p.hardware_plan_sha256) != (
                c.requirement_report_sha256,
                c.target_sha256,
                fingerprint(request.plan.hardware),
            ) or p.parent_specification_sha256 != fingerprint(parent):
                raise ValueError("MOCK_CANDIDATE_CONTEXT_MISMATCH")
            field = p.patch.field.split(".")[-1]
            if (
                parent.resource_limits is None
                or getattr(parent.resource_limits, field, None) != p.patch.before
            ):
                raise ValueError("MOCK_CANDIDATE_STALE_PATCH")
            expected = parent.model_dump(mode="json")
            expected.update(
                harness_id=str(p.candidate.resulting_harness_id),
                parent_harness_id=str(parent.harness_id),
                version="mock-candidate-" + str(p.candidate.candidate_id),
            )
            expected["resource_limits"][field] = p.patch.after
            if content_hash(expected) != fingerprint(p.specification):
                raise ValueError("MOCK_CANDIDATE_UNPLANNED_CHANGE")
            key = fingerprint(p.specification.resource_limits)
            if key in seen:
                raise ValueError("DUPLICATE_EFFECTIVE_MOCK_CANDIDATE")
            seen.add(key)
            if (
                outcome.comparison
                and set(outcome.comparison.comparison.baseline_ids) != baseline_ids
            ):
                raise ValueError("MOCK_COMPARISON_BASELINE_MISMATCH")
            if outcome.decision == "MOCK_ACCEPTED":
                parent = p.specification
        if self.used_runs != len(self.baseline) + sum(len(o.benchmarks) for o in self.outcomes):
            raise ValueError("MOCK_RUN_ACCOUNTING_MISMATCH")
        if (
            self.iterations != len(self.outcomes)
            or self.iterations
            > min(self.request.max_iterations, self.request.budget.max_candidates)
            or self.used_runs > self.request.budget.max_runs
        ):
            raise ValueError("MOCK_ITERATION_BUDGET_MISMATCH")
        if [o.iteration for o in self.outcomes] != list(range(1, len(self.outcomes) + 1)) or len(
            {o.plan.candidate.candidate_id for o in self.outcomes}
        ) != len(self.outcomes):
            raise ValueError("MOCK_ITERATION_IDENTITY_MISMATCH")
        if any(b.execution_evidence != "SIMULATED" for b in self.baseline):
            raise ValueError("MOCK_BASELINE_EVIDENCE_MISMATCH")
        selected = next(
            (
                o
                for o in self.outcomes
                if o.plan.candidate.candidate_id == self.selected_candidate_id
            ),
            None,
        )
        if self.selected_candidate_id is None:
            if fingerprint(self.final_specification) != fingerprint(
                self.baseline_specification
            ) or (fingerprint(self.final_plan) != fingerprint(self.request.plan)):
                raise ValueError("MOCK_BASELINE_WAS_NOT_PRESERVED")
        elif (
            selected is None
            or selected.decision != "MOCK_ACCEPTED"
            or (
                fingerprint(selected.plan.specification) != fingerprint(self.final_specification)
                or self.final_plan.mock_harness_specification is None
                or fingerprint(self.final_plan.mock_harness_specification)
                != fingerprint(self.final_specification)
            )
        ):
            raise ValueError("MOCK_FINAL_SELECTION_MISMATCH")
        return self
