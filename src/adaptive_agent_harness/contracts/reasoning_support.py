"""External numeric reasoning signals, never a selection or an authorization."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .decision_advisor import (
    AdvisorCandidate,
    AdvisorHardware,
    AdvisorMetric,
    AdvisorModel,
    HarnessScoringBinding,
    LayaChoiceSignal,
    WorkerObservation,
)


class ReasoningScore(Contract):
    candidate_id: UUID
    raw_score: float = Field(strict=True, ge=0)
    score_type: Literal[
        "LEGACY_NORMALIZED_ORDINAL",
        "BINARY_SIGNAL",
        "ORDINAL_EXPECTED_INDEX",
        "CHOICE_RELATIVE_PROBABILITY",
    ]
    ordinal_levels: int | None = Field(default=None, ge=2, le=16, strict=True)
    calibration_status: Literal["UNCALIBRATED"] = "UNCALIBRATED"
    uncertainty_status: Literal["UNKNOWN"] = "UNKNOWN"

    @model_validator(mode="after")
    def score_domain(self):
        if self.score_type == "ORDINAL_EXPECTED_INDEX":
            if self.ordinal_levels is None or self.raw_score > self.ordinal_levels - 1:
                raise ValueError("REASONING_ORDINAL_DOMAIN_INVALID")
        elif self.ordinal_levels is not None or self.raw_score > 1:
            raise ValueError("REASONING_SCORE_DOMAIN_INVALID")
        return self


class PairedMeasurementSummary(Contract):
    candidate_id: UUID
    candidate_workers: Literal[2, 4]
    source_sha256: SHA256
    plan_sha256: SHA256
    records_sha256: SHA256
    measured_per_arm: Literal[10] = 10
    baseline_mean_seconds: float = Field(gt=0)
    candidate_mean_seconds: float = Field(gt=0)
    bootstrap_95_ci_improvement_fraction: tuple[float, float]
    direction: Literal["IMPROVED", "REGRESSED", "INCONCLUSIVE"]
    evidence: Literal["MEASURED"] = "MEASURED"


class ReasoningSupport(Contract):
    choice_signal: LayaChoiceSignal | None = Field(default=None, exclude_if=lambda v: v is None)
    paired_measurements: tuple[PairedMeasurementSummary, ...] = Field(
        default=(), max_length=2, exclude_if=lambda v: not v
    )
    role: Literal["UNTRUSTED_EXTERNAL_REASONING_DATA"] = "UNTRUSTED_EXTERNAL_REASONING_DATA"
    problem_summary: Literal["HARNESS_CANDIDATE_COMPARISON"] = "HARNESS_CANDIDATE_COMPARISON"
    objective: Literal["LATENCY", "MEMORY", "CPU", "RELIABILITY", "UNKNOWN"]
    status: Literal["ADVISORY", "ADVISOR_UNAVAILABLE", "UNKNOWN"]
    input_evidence_sha256: SHA256
    record_sha256: SHA256
    model: AdvisorModel
    evaluated_at: AwareDatetime
    comparison_set: tuple[UUID, ...] = Field(min_length=1, max_length=16)
    core_constraints: tuple[AdvisorCandidate, ...] = Field(min_length=1, max_length=16)
    evaluation_conditions: AdvisorHardware
    scores: tuple[ReasoningScore, ...] = Field(default=(), max_length=16)
    unknowns: tuple[Literal["CALIBRATION", "UNCERTAINTY", "PERFORMANCE_IMPROVEMENT"], ...] = (
        "CALIBRATION",
        "UNCERTAINTY",
        "PERFORMANCE_IMPROVEMENT",
    )
    interpretation_limits: Literal[
        "RAW_SIGNALS_NOT_CORRECTNESS_PROBABILITIES_OR_SPEEDUP;LLM_MAY_DISAGREE;CORE_AND_USER_DECIDE"
    ] = "RAW_SIGNALS_NOT_CORRECTNESS_PROBABILITIES_OR_SPEEDUP;LLM_MAY_DISAGREE;CORE_AND_USER_DECIDE"
    execution_authority: Literal[False] = False
    worker_evidence: WorkerObservation | None = Field(default=None, exclude_if=lambda v: v is None)

    scoring: HarnessScoringBinding | None = Field(default=None, exclude_if=lambda v: v is None)
    benchmark: tuple[AdvisorMetric, ...] = Field(default=(), exclude_if=lambda v: not v)
    relative_preference: tuple[UUID, ...] = Field(default=(), exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def complete_set(self):
        ids = self.comparison_set
        if len({p.candidate_id for p in self.paired_measurements}) != len(
            self.paired_measurements
        ) or any(p.candidate_id not in ids for p in self.paired_measurements):
            raise ValueError("REASONING_PAIRED_CANDIDATE_INVALID")
        if len(set(ids)) != len(ids) or tuple(c.candidate_id for c in self.core_constraints) != ids:
            raise ValueError("REASONING_COMPARISON_SET_INVALID")
        score_ids = tuple(s.candidate_id for s in self.scores)
        if self.status == "ADVISORY":
            if len(score_ids) != len(ids) or set(score_ids) != set(ids):
                raise ValueError("REASONING_SCORE_SET_INVALID")
        elif self.scores:
            raise ValueError("REASONING_UNAVAILABLE_NOT_SUCCESS")
        if self.choice_signal is not None:
            from .base import content_hash

            signal = self.choice_signal
            expected = {p.candidate_id: p.probability for p in signal.probabilities}
            if (
                signal.model != self.model
                or signal.input_sha256 != self.input_evidence_sha256
                or signal.candidate_set_sha256
                != content_hash([c.model_dump(mode="json") for c in self.core_constraints])
                or set(expected) != set(ids)
                or any(
                    s.score_type != "CHOICE_RELATIVE_PROBABILITY"
                    or s.raw_score != expected.get(s.candidate_id)
                    for s in self.scores
                )
            ):
                raise ValueError("REASONING_CHOICE_SIGNAL_CHANGED")
        elif any(s.score_type == "CHOICE_RELATIVE_PROBABILITY" for s in self.scores):
            raise ValueError("REASONING_CHOICE_SIGNAL_REQUIRED")
        if self.scoring is not None:
            from .base import content_hash

            if (
                self.scoring.candidate_set_sha256
                != content_hash([c.model_dump(mode="json") for c in self.core_constraints])
                or self.scoring.metric_summary_sha256
                != content_hash([m.model_dump(mode="json") for m in self.benchmark])
                or self.scoring.model != self.model
            ):
                raise ValueError("REASONING_SCORING_BINDING_CHANGED")
            expected = tuple(
                s.candidate_id
                for s in sorted(self.scores, key=lambda s: (-s.raw_score, str(s.candidate_id)))
            )
            if self.relative_preference != expected:
                raise ValueError("REASONING_PREFERENCE_CHANGED")
        elif self.benchmark or self.relative_preference:
            raise ValueError("REASONING_SCORING_BINDING_REQUIRED")
        return self
