"""Exact AAH projection into Laya's arbitrary-JSON state and typed choice questions."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .decision_advisor import AdvisorHardware, AdvisorMetric, ScoringRequirements
from .parallelism import Parallelism
from .profiles import ResourceLimits


class ChoiceData(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, allow_inf_nan=False, hide_input_in_errors=True
    )


class ChoiceChange(ChoiceData):
    before: float | int | None
    after: float | int | None


class ChoiceCandidate(ChoiceData):
    candidate_id: str = Field(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    resources: ResourceLimits
    design_purpose: Literal[
        "UNKNOWN", "LOW_MEMORY", "LOW_LATENCY", "BALANCED", "RELIABILITY", "CPU_EFFICIENCY"
    ]
    parallelism: Parallelism | None = Field(default=None, exclude_if=lambda v: v is None)
    change_scope: Literal["HARNESS_RESOURCE_LIMITS", "HARNESS_PARALLELISM"]
    resource_changes: dict[Literal["cpu_cores", "ram_bytes"], ChoiceChange] | None
    core_verdict: Literal["FIT"]
    resource_policy: Literal["PASS"]
    compatibility_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ChoiceAgent(ChoiceData):
    type: Literal["UNKNOWN", "DECLARED_CPU", "DECLARED_GPU"]
    role: Literal["UNKNOWN"]
    requirements: ScoringRequirements | None
    python_file_count: int = Field(ge=0)
    dependency_count: int = Field(ge=0)


class ChoiceBaseline(ChoiceData):
    parallelism: Parallelism | None = Field(default=None, exclude_if=lambda v: v is None)
    resources: ResourceLimits | None
    harness_sha256: tuple[str, ...]
    benchmark_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence: Literal["MEASURED", "SIMULATED"]
    metrics: tuple[AdvisorMetric, ...]


class ChoiceState(ChoiceData):
    purpose: Literal["INITIAL", "ADAPTATION"]
    hardware: AdvisorHardware
    agent: ChoiceAgent
    objective: Literal["LATENCY", "MEMORY", "CPU", "RELIABILITY", "UNKNOWN"]
    candidates: tuple[ChoiceCandidate, ...] = Field(min_length=1, max_length=3)
    baseline: ChoiceBaseline | None
    candidate_set_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    unknowns: tuple[
        Literal["UNVALIDATED_PREFERENCE_NOT_SUCCESS_OR_SPEEDUP", "USER_APPROVAL_REQUIRED"], ...
    ]


class ChoiceQuestion(ChoiceData):
    type: Literal["choice"]
    instructions: str = Field(min_length=1, max_length=512)
    criteria: dict[str, str] = Field(min_length=1, max_length=3)


class LayaChoiceInput(ChoiceData):
    state: ChoiceState
    questions: dict[str, ChoiceQuestion]

    @model_validator(mode="after")
    def comparison(self):
        ids = [c.candidate_id for c in self.state.candidates]
        if len(ids) != len(set(ids)) or set(self.questions) != {"harness_candidate"}:
            raise ValueError("LAYA_CHOICE_COMPARISON_INVALID")
        if set(self.questions["harness_candidate"].criteria) != set(ids):
            raise ValueError("LAYA_CHOICE_CRITERIA_IDS_CHANGED")
        if (self.state.purpose == "ADAPTATION") != (self.state.baseline is not None):
            raise ValueError("LAYA_CHOICE_BASELINE_REQUIRED")
        return self
