"""Synthetic scoring benchmark evidence; never a measured performance claim."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import SHA256, Contract, content_hash
from .decision_advisor import AdvisorCandidate, AdvisorInput, AdvisorRecord
from .incubation import BenchmarkResult
from .profiles import AgentProfile, ResourceLimits, TargetProfile


class ScoringBenchmarkCandidate(Contract):
    candidate_id: UUID
    label: Literal["A", "B", "C", "M1", "M2", "M3"]
    resources: ResourceLimits
    design_purpose: Literal["LOW_MEMORY", "BALANCED", "LOW_LATENCY", "CPU_EFFICIENCY"]
    change_field: Literal[
        "INITIAL", "resource_limits.cpu_cores", "resource_limits.ram_bytes", "worker_count"
    ]
    worker_count: int | None = Field(default=None, ge=1, le=4, strict=True)

    @model_validator(mode="after")
    def explicit_worker_change(self):
        if (self.change_field == "worker_count") != (self.worker_count is not None):
            raise ValueError("BENCHMARK_WORKER_CHANGE_BINDING_INVALID")
        return self


class ScoringBenchmarkCase(Contract):
    purpose: Literal["INITIAL", "ADAPTATION"]
    evidence_kind: Literal["SIMULATED"] = "SIMULATED"
    agent_role: Literal["CPU_VIDEO_ANALYSIS"] = "CPU_VIDEO_ANALYSIS"
    agent: AgentProfile
    target: TargetProfile
    baseline_resources: ResourceLimits
    baseline: BenchmarkResult | None = None
    latency_target_seconds: float | None = Field(default=None, gt=0)
    candidates: tuple[ScoringBenchmarkCandidate, ...] = Field(min_length=3, max_length=3)
    recommendation_oracle: Literal[None] = None
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def synthetic_baseline(self):
        if len({c.candidate_id for c in self.candidates}) != 3:
            raise ValueError("BENCHMARK_DUPLICATE_CANDIDATE")
        if (self.purpose == "ADAPTATION") != (self.baseline is not None):
            raise ValueError("BENCHMARK_BASELINE_PURPOSE_MISMATCH")
        labels = {c.label for c in self.candidates}
        if labels != ({"A", "B", "C"} if self.purpose == "INITIAL" else {"M1", "M2", "M3"}):
            raise ValueError("BENCHMARK_LABELS_PURPOSE_MISMATCH")
        for c in self.candidates:
            if (self.purpose == "INITIAL") != (c.change_field == "INITIAL"):
                raise ValueError("BENCHMARK_CHANGE_PURPOSE_MISMATCH")
            if self.purpose == "ADAPTATION":
                field = c.change_field.removeprefix("resource_limits.")
                if any(
                    getattr(c.resources, name) != getattr(self.baseline_resources, name)
                    for name in ("cpu_cores", "ram_bytes")
                    if name != field
                ):
                    raise ValueError("BENCHMARK_UNDECLARED_RESOURCE_CHANGE")
        if self.baseline is not None and (
            self.baseline.execution_evidence != "SIMULATED"
            or any(m.evidence != "SIMULATED" for m in self.baseline.metrics)
            or self.baseline.agent_source_sha256 != self.agent.source.content_sha256
            or self.baseline.agent_id != self.agent.agent_id
            or content_hash(self.baseline.target.model_dump(mode="json"))
            != content_hash(self.target.model_dump(mode="json"))
        ):
            raise ValueError("BENCHMARK_SYNTHETIC_EVIDENCE_REQUIRED")
        return self

    @property
    def digest(self):
        return content_hash(self.model_dump(mode="json"))


class ScoringExclusion(Contract):
    candidate_id: UUID
    reason: Literal[
        "CORE_NOT_FIT", "RESOURCE_POLICY_NOT_PASS", "WORKER_CONFIGURATION_INTERFACE_UNKNOWN"
    ]


class ScoringBenchmarkPreparation(Contract):
    case_sha256: SHA256
    candidate_set_sha256: SHA256
    core_candidates: tuple[AdvisorCandidate, ...]
    exclusions: tuple[ScoringExclusion, ...]
    context: AdvisorInput | None
    status: Literal["MOCK_READY", "BLOCKED"]
    execution_authority: Literal[False] = False


class ScoringBenchmarkObservation(Contract):
    variant: Literal["A_OPENAI_CORE", "B_OPENAI_MOCK_CORE", "C_OPENAI_LAYA_CORE"]
    case_sha256: SHA256
    candidate_set_sha256: SHA256
    status: Literal["OFFLINE_CORE_ONLY", "MOCK_VERIFIED", "NOT_RUN"]
    record: AdvisorRecord | None = None
    recommendation_candidate_id: UUID | None = None
    recommendation_accuracy: Literal[None] = None
    compatibility_violation_rate: float | None = Field(default=None, ge=0, le=1)
    measured_improvement_fraction: Literal[None] = None
    initialization_ms: float | None = Field(default=None, ge=0)
    inference_ms: float | None = Field(default=None, ge=0)
    loading_peak_rss_bytes: int | None = Field(default=None, ge=0)
    inference_peak_rss_bytes: int | None = Field(default=None, ge=0)
    cpu_seconds: float | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    api_cost_usd: float | None = Field(default=None, ge=0)
    actual_llm_requests: Literal[0] = 0
    actual_worker_runs: Literal[0] = 0
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def offline_observation_only(self):
        expected = {
            "A_OPENAI_CORE": "OFFLINE_CORE_ONLY",
            "B_OPENAI_MOCK_CORE": "MOCK_VERIFIED",
            "C_OPENAI_LAYA_CORE": "NOT_RUN",
        }
        if self.status != expected[self.variant]:
            raise ValueError("BENCHMARK_VARIANT_EVIDENCE_MISMATCH")
        if self.variant == "B_OPENAI_MOCK_CORE":
            if self.record is None or self.record.evidence_kind != "MOCK_VERIFIED":
                raise ValueError("BENCHMARK_MOCK_EVIDENCE_REQUIRED")
            if (
                self.record.context.scoring is None
                or self.record.context.scoring.candidate_set_sha256 != self.candidate_set_sha256
            ):
                raise ValueError("BENCHMARK_RECORD_COMPARISON_SET_CHANGED")
        elif self.record is not None:
            raise ValueError("BENCHMARK_UNEXECUTED_RECORD_FORBIDDEN")
        if any(
            getattr(self, f) is not None
            for f in (
                "initialization_ms",
                "inference_ms",
                "loading_peak_rss_bytes",
                "inference_peak_rss_bytes",
                "cpu_seconds",
                "input_tokens",
                "output_tokens",
                "total_tokens",
                "api_cost_usd",
            )
        ):
            raise ValueError("BENCHMARK_UNMEASURED_MUST_REMAIN_UNKNOWN")
        return self
