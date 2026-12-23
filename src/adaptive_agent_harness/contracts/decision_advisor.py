"""Bounded, non-authoritative advice; no source text, logs, credentials or executable fields."""

from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool, model_validator

from .base import SHA256, Contract, content_hash
from .parallelism import Parallelism
from .profiles import CompatibilityVerdict, ResourceLimits

FailureKind = Literal["OOM", "TIMEOUT", "NONZERO_EXIT", "DEPENDENCY", "POLICY", "UNKNOWN"]


class AdvisorModel(Contract):
    model_id: Literal[
        "mock/laya-fixture",
        "convaiinnovations/laya",
        "convaiinnovations/laya-multilingual",
        "convaiinnovations/laya-typed-decisions",
    ]
    revision: str = Field(pattern=r"^(fixture-v1|[0-9a-f]{40})$")
    weights_sha256: SHA256


class AdvisorConfiguration(Contract):
    mode: Literal["DISABLED", "ADVISORY", "EVALUATED"] = "DISABLED"
    backend: Literal["DISABLED", "MOCK", "LAYA"] = "DISABLED"
    reviewed_policy_sha256: SHA256 | None = None
    model: AdvisorModel | None = None
    device: Literal["cpu"] = "cpu"
    max_concurrent: Literal[1] = 1
    max_loaded_models: Literal[1] = 1
    max_input_bytes: int = Field(default=16384, ge=1024, le=65536)
    max_output_bytes: int = Field(default=32768, ge=1024, le=65536)
    timeout_seconds: float = Field(default=2, gt=0, le=30)
    memory_budget_bytes: int = Field(default=2 * 1024**3, ge=128 * 1024**2, le=4 * 1024**3)
    automatic_execution: Literal[False] = False

    @model_validator(mode="after")
    def explicit_mode(self):
        if self.mode == "EVALUATED":
            raise ValueError("ADVISOR_EVALUATED_NOT_ENABLED")
        if self.mode == "ADVISORY" and (
            self.backend == "DISABLED" or self.model is None or self.reviewed_policy_sha256 is None
        ):
            raise ValueError("ADVISOR_EXPLICIT_MODEL_POLICY_REQUIRED")
        if self.mode == "DISABLED" and self.backend != "DISABLED":
            raise ValueError("ADVISOR_DISABLED_BACKEND_REQUIRED")
        if (
            self.model
            and self.mode == "ADVISORY"
            and ((self.backend == "MOCK") != (self.model.model_id == "mock/laya-fixture"))
        ):
            raise ValueError("ADVISOR_BACKEND_MODEL_MISMATCH")
        return self


class AdvisorHardware(Contract):
    cpu_total: float | None = Field(default=None, gt=0)
    cpu_available: float | None = Field(default=None, ge=0)
    ram_total_bytes: int | None = Field(default=None, gt=0)
    ram_available_bytes: int | None = Field(default=None, ge=0)
    gpu_present: StrictBool | None = None
    budget: ResourceLimits | None = None


class AdvisorMetric(Contract):
    name: Literal[
        "wall_clock",
        "cpu_seconds",
        "memory_peak",
        "peak_memory_bytes",
        "error_rate",
        "cpu_utilization",
    ]
    value: float | None = Field(default=None, ge=0)
    unit: Literal["s", "bytes", "fraction"]
    evidence: Literal["MEASURED", "SIMULATED", "UNKNOWN"] = "UNKNOWN"
    reference_sha256: SHA256

    sample_count: int | None = Field(default=None, ge=1, le=1000, exclude_if=lambda v: v is None)
    sample_minimum: float | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)
    sample_maximum: float | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)
    aggregation: Literal["MEDIAN"] | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def measured_value(self):
        if self.aggregation is not None and (
            self.sample_count is None
            or self.sample_minimum is None
            or self.sample_maximum is None
            or self.value is None
            or not self.sample_minimum <= self.value <= self.sample_maximum
        ):
            raise ValueError("ADVISOR_AGGREGATE_EVIDENCE_INVALID")
        if self.aggregation is None and any(
            v is not None for v in (self.sample_count, self.sample_minimum, self.sample_maximum)
        ):
            raise ValueError("ADVISOR_AGGREGATION_REQUIRED")
        if self.name == "cpu_utilization" and (
            self.unit != "fraction" or (self.value is not None and self.value > 1)
        ):
            raise ValueError("ADVISOR_CPU_UTILIZATION_DOMAIN_INVALID")
        if (self.value is None) != (self.evidence == "UNKNOWN"):
            raise ValueError("ADVISOR_METRIC_EVIDENCE_MISMATCH")
        return self


class FailureEvidence(Contract):
    kind: FailureKind
    evidence_sha256: SHA256
    observed: StrictBool = False


class AdvisorCandidate(Contract):
    candidate_id: UUID
    resources: ResourceLimits
    parallelism: Parallelism | None = Field(default=None, exclude_if=lambda v: v is None)
    compatibility: CompatibilityVerdict
    compatibility_sha256: SHA256
    resource_policy: Literal["PASS", "BLOCKED", "UNKNOWN"] = "UNKNOWN"


class HarnessCandidateProposal(Contract):
    candidate_id: UUID
    resources: ResourceLimits
    design_purpose: Literal[
        "LOW_MEMORY", "LOW_LATENCY", "BALANCED", "RELIABILITY", "CPU_EFFICIENCY"
    ]
    parallelism: Parallelism | None = Field(default=None, exclude_if=lambda v: v is None)
    change_scope: Literal["HARNESS_RESOURCE_LIMITS", "HARNESS_PARALLELISM"] = (
        "HARNESS_RESOURCE_LIMITS"
    )

    @model_validator(mode="after")
    def explicit_runtime_change(self):
        if (self.parallelism is not None) != (self.change_scope == "HARNESS_PARALLELISM"):
            raise ValueError("SCORING_PARALLELISM_SCOPE_REQUIRED")
        return self


class HarnessCandidateProposals(Contract):
    """LLM proposes three distinct options by default; fewer are never padded."""

    purpose: Literal["INITIAL", "ADAPTATION"]
    desired_count: Literal[3] = 3
    candidates: tuple[HarnessCandidateProposal, ...] = Field(min_length=1, max_length=3)
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def distinct_configurations(self):
        if len({c.candidate_id for c in self.candidates}) != len(self.candidates) or len(
            {
                content_hash(
                    {
                        "resources": c.resources.model_dump(mode="json"),
                        "parallelism": c.parallelism.model_dump(mode="json")
                        if c.parallelism
                        else None,
                    }
                )
                for c in self.candidates
            }
        ) != len(self.candidates):
            raise ValueError("SCORING_DISTINCT_CANDIDATES_REQUIRED")
        return self


class ScoringRequirements(Contract):
    min_cpu_cores: int | None = Field(default=None, gt=0, strict=True)
    min_ram_bytes: int | None = Field(default=None, gt=0, strict=True)
    gpu_required: StrictBool | None = None
    cuda_required: StrictBool | None = None


class HarnessScoringBinding(Contract):
    """Comparison-local provenance; no candidate selection or approval."""

    purpose: Literal["INITIAL", "ADAPTATION"]
    hardware_sha256: SHA256
    agent_sha256: SHA256
    candidate_set_sha256: SHA256
    proposed_set_sha256: SHA256
    excluded_candidates: tuple[AdvisorCandidate, ...] = Field(default=(), max_length=3)
    python_file_count: int = Field(ge=0, strict=True)
    dependency_count: int = Field(ge=0, strict=True)
    gpu_required: StrictBool | None = None
    agent_role: Literal["UNKNOWN"] = "UNKNOWN"
    benchmark_evidence: Literal["MEASURED", "SIMULATED"] = Field(
        default="MEASURED", exclude_if=lambda v: v == "MEASURED"
    )
    benchmark_sha256: SHA256 | None = None
    metric_summary_sha256: SHA256
    model: AdvisorModel
    scoring_policy_sha256: SHA256

    requirements: ScoringRequirements | None = Field(default=None, exclude_if=lambda v: v is None)
    candidate_details: tuple[HarnessCandidateProposal, ...] = Field(
        default=(), exclude_if=lambda v: not v
    )
    baseline_parallelism: Parallelism | None = Field(default=None, exclude_if=lambda v: v is None)
    baseline_resources: ResourceLimits | None = Field(default=None, exclude_if=lambda v: v is None)
    baseline_harness_sha256: tuple[SHA256, ...] = Field(default=(), exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def measured_baseline_required(self):
        if (self.purpose == "ADAPTATION") != (self.benchmark_sha256 is not None):
            raise ValueError("SCORING_BASELINE_PURPOSE_MISMATCH")
        return self


class AdvisorInput(Contract):
    task: Literal["CANDIDATE_PRIORITY", "COMPATIBILITY", "FAILURE_CAUSE"] = "CANDIDATE_PRIORITY"
    agent_type: Literal["UNKNOWN", "DECLARED_CPU", "DECLARED_GPU"] = "UNKNOWN"
    source_sha256: SHA256
    target_sha256: SHA256
    hardware: AdvisorHardware
    candidates: tuple[AdvisorCandidate, ...] = Field(default=(), max_length=16)
    benchmark: tuple[AdvisorMetric, ...] = Field(default=(), max_length=32)
    objective: Literal["LATENCY", "MEMORY", "CPU", "RELIABILITY", "UNKNOWN"] = "UNKNOWN"
    failures: tuple[FailureEvidence, ...] = Field(default=(), max_length=16)

    scoring: HarnessScoringBinding | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def unique_candidates(self):
        if len({c.candidate_id for c in self.candidates}) != len(self.candidates):
            raise ValueError("ADVISOR_DUPLICATE_INPUT_CANDIDATE")
        if self.task != "FAILURE_CAUSE" and not self.candidates:
            raise ValueError("ADVISOR_CANDIDATES_REQUIRED")
        if self.scoring is not None:
            if any(
                c.compatibility != "FIT" or c.resource_policy != "PASS" for c in self.candidates
            ):
                raise ValueError("SCORING_ONLY_COMPATIBLE_CANDIDATES_ALLOWED")
            if (
                len(self.candidates) > 3
                or any(
                    c.compatibility == "FIT" and c.resource_policy == "PASS"
                    for c in self.scoring.excluded_candidates
                )
                or set(c.candidate_id for c in self.candidates)
                & set(c.candidate_id for c in self.scoring.excluded_candidates)
            ):
                raise ValueError("SCORING_CORE_FILTER_INVALID")
            if self.scoring.candidate_set_sha256 != content_hash(
                [c.model_dump(mode="json") for c in self.candidates]
            ) or self.scoring.metric_summary_sha256 != content_hash(
                [m.model_dump(mode="json") for m in self.benchmark]
            ):
                raise ValueError("SCORING_COMPARISON_EVIDENCE_CHANGED")
            if self.scoring.purpose == "ADAPTATION" and (
                not self.benchmark
                or any(
                    m.evidence not in (self.scoring.benchmark_evidence, "UNKNOWN")
                    for m in self.benchmark
                )
                or not any(m.evidence == self.scoring.benchmark_evidence for m in self.benchmark)
            ):
                raise ValueError("SCORING_MEASURED_BASELINE_REQUIRED")
            if self.scoring.purpose == "INITIAL" and self.benchmark:
                raise ValueError("SCORING_INITIAL_BASELINE_FORBIDDEN")
        return self

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))


class CandidateScore(Contract):
    candidate_id: UUID
    score: float = Field(ge=0, le=1, strict=True)
    rank: int = Field(ge=1, le=16, strict=True)
    confidence: float | None = Field(default=None, ge=0, le=1, strict=True)
    confidence_meaning: Literal["UNKNOWN", "UNVALIDATED_MODEL_SIGNAL"] = "UNKNOWN"
    judgment: Literal["UNVERIFIED_MODEL_INFERENCE"] = "UNVERIFIED_MODEL_INFERENCE"
    raw_score: float | None = Field(
        default=None, ge=0, le=1, strict=True, exclude_if=lambda v: v is None
    )
    score_type: Literal[
        "LEGACY_NORMALIZED_ORDINAL", "BINARY_SIGNAL", "CHOICE_RELATIVE_PROBABILITY"
    ] = Field(
        default="LEGACY_NORMALIZED_ORDINAL", exclude_if=lambda v: v == "LEGACY_NORMALIZED_ORDINAL"
    )

    @model_validator(mode="after")
    def unknown_confidence(self):
        if (self.score_type != "LEGACY_NORMALIZED_ORDINAL" and self.raw_score != self.score) or (
            self.score_type == "LEGACY_NORMALIZED_ORDINAL" and self.raw_score is not None
        ):
            raise ValueError("ADVISOR_RAW_SCORE_BINDING_CHANGED")
        if (self.confidence is None) != (self.confidence_meaning == "UNKNOWN"):
            raise ValueError("ADVISOR_CONFIDENCE_MEANING_MISMATCH")
        return self


class WorkerObservation(Contract):
    receipt_sha256: SHA256
    input_sha256: SHA256
    model_sha256: SHA256
    worker_status: Literal["SUCCESS"] = "SUCCESS"
    cleanup_confirmed: Literal[True] = True
    elapsed_ms: float = Field(ge=0)


class ChoiceProbability(Contract):
    candidate_id: UUID
    probability: float = Field(ge=0, le=1, strict=True)


class LayaChoiceSignal(Contract):
    wire_input_sha256: SHA256 | None = Field(default=None, exclude_if=lambda v: v is None)
    model_selected_candidate_id: UUID
    probabilities: tuple[ChoiceProbability, ...] = Field(min_length=1, max_length=3)
    confidence: float = Field(ge=0, le=1, strict=True)
    confidence_meaning: Literal["NORMALIZED_ENTROPY_CONCENTRATION"] = (
        "NORMALIZED_ENTROPY_CONCENTRATION"
    )
    answer_confidence: float | None = Field(default=None, ge=0, le=1, strict=True)
    model: AdvisorModel
    candidate_set_sha256: SHA256
    input_sha256: SHA256
    laya_input_sha256: SHA256
    calibration_status: Literal["UNVALIDATED_FOR_AAH"] = "UNVALIDATED_FOR_AAH"
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def distribution(self):
        ids = [p.candidate_id for p in self.probabilities]
        values = {p.candidate_id: p.probability for p in self.probabilities}
        # Official outputs round each probability to four decimal places. No renormalization.
        if len(ids) != len(set(ids)) or abs(sum(values.values()) - 1) > len(ids) * 0.00005 + 1e-9:
            raise ValueError("LAYA_CHOICE_DISTRIBUTION_INVALID")
        if self.model_selected_candidate_id not in values or values[
            self.model_selected_candidate_id
        ] != max(values.values()):
            raise ValueError("LAYA_CHOICE_SELECTED_ID_INVALID")
        if (
            self.answer_confidence is not None
            and abs(self.answer_confidence - max(values.values())) > 0.0001
        ):
            raise ValueError("LAYA_CHOICE_ANSWER_CONFIDENCE_INVALID")
        return self


class AdvisorResponse(Contract):
    choice_signal: LayaChoiceSignal | None = Field(default=None, exclude_if=lambda v: v is None)
    input_sha256: SHA256
    model: AdvisorModel
    scores: tuple[CandidateScore, ...] = Field(default=(), max_length=16)
    failure_ranking: tuple[FailureKind, ...] = Field(default=(), max_length=16)
    # Optional synthetic observation only; not OS-enforced memory measurement.
    simulated_memory_peak_bytes: int | None = Field(default=None, ge=0)
    worker_evidence: WorkerObservation | None = Field(default=None, exclude_if=lambda v: v is None)


class AdvisorRecord(Contract):
    context: AdvisorInput
    input_sha256: SHA256
    configuration: AdvisorConfiguration
    status: Literal["DISABLED", "ADVISORY", "UNKNOWN", "ADVISOR_UNAVAILABLE"]
    response: AdvisorResponse | None = None
    eligible_candidate_ids: tuple[UUID, ...] = ()
    core_order: tuple[UUID, ...] = ()
    advisory_order: tuple[UUID, ...] = ()
    elapsed_ms: float = Field(ge=0)
    evidence_kind: Literal["DISABLED", "MOCK_VERIFIED", "UNVERIFIED"]
    error_code: (
        Literal[
            "POLICY_CHANGED",
            "MODEL_NOT_INSTALLED",
            "MODEL_EXECUTION_NOT_APPROVED",
            "TIMEOUT",
            "OOM",
            "INVALID_RESPONSE",
            "MODEL_CHANGED",
            "EVIDENCE_CHANGED",
            "INPUT_LIMIT",
            "BUSY",
            "ADAPTER_ERROR",
        ]
        | None
    ) = None
    execution_authority: Literal[False] = False
    selected_candidate_id: Literal[None] = None
    score_meaning: Literal[
        "UNVALIDATED_NORMALIZED_ORDINAL_NOT_PROBABILITY_OR_SPEEDUP",
        "UNVALIDATED_BINARY_SIGNAL_NOT_CALIBRATED_OR_SPEEDUP",
        "UNVALIDATED_CHOICE_DISTRIBUTION_NOT_SUCCESS_OR_SPEEDUP",
    ] = "UNVALIDATED_NORMALIZED_ORDINAL_NOT_PROBABILITY_OR_SPEEDUP"

    @model_validator(mode="after")
    def bound_evidence(self):
        if self.input_sha256 != self.context.digest:
            raise ValueError("ADVISOR_INPUT_EVIDENCE_CHANGED")
        ids = tuple(c.candidate_id for c in self.context.candidates)
        fit = tuple(
            c.candidate_id
            for c in self.context.candidates
            if c.compatibility == "FIT" and c.resource_policy == "PASS"
        )
        if self.core_order != ids or self.eligible_candidate_ids != fit:
            raise ValueError("ADVISOR_CORE_EVIDENCE_CHANGED")
        if self.status == "DISABLED" and (self.configuration.mode != "DISABLED" or self.response):
            raise ValueError("ADVISOR_DISABLED_RESULT_INVALID")
        if self.status != "ADVISORY":
            if self.response or self.advisory_order:
                raise ValueError("ADVISOR_UNAVAILABLE_NOT_SUCCESS")
        else:
            r = self.response
            if (
                r is None
                or self.configuration.mode != "ADVISORY"
                or content_hash(r.model.model_dump(mode="json"))
                != content_hash(self.configuration.model.model_dump(mode="json"))
                or r.input_sha256 != self.input_sha256
            ):
                raise ValueError("ADVISOR_RESPONSE_BINDING_CHANGED")
            score_ids = [s.candidate_id for s in r.scores]
            w = r.worker_evidence
            if w is not None and (
                w.input_sha256 != self.input_sha256
                or w.model_sha256 != r.model.weights_sha256
                or any(
                    s.score_type not in ("BINARY_SIGNAL", "CHOICE_RELATIVE_PROBABILITY")
                    for s in r.scores
                )
            ):
                raise ValueError("ADVISOR_WORKER_EVIDENCE_CHANGED")
            if any(s.score_type != "LEGACY_NORMALIZED_ORDINAL" for s in r.scores) and w is None:
                raise ValueError("ADVISOR_WORKER_EVIDENCE_REQUIRED")
            if r.choice_signal is not None:
                from adaptive_agent_harness.advisor.laya_choice import validate_choice_binding

                validate_choice_binding(self.context, r.model, r.choice_signal)
                expected = {p.candidate_id: p.probability for p in r.choice_signal.probabilities}
                if any(
                    s.score_type != "CHOICE_RELATIVE_PROBABILITY"
                    or s.score != expected.get(s.candidate_id)
                    for s in r.scores
                ):
                    raise ValueError("LAYA_CHOICE_SCORES_CHANGED")
            elif any(s.score_type == "CHOICE_RELATIVE_PROBABILITY" for s in r.scores):
                raise ValueError("LAYA_CHOICE_SIGNAL_REQUIRED")
            if len(score_ids) != len(ids) or set(score_ids) != set(ids):
                raise ValueError("ADVISOR_OUTPUT_CANDIDATES_MISMATCH")
            ordered = tuple(
                s.candidate_id
                for s in sorted(r.scores, key=lambda s: (-s.score, str(s.candidate_id)))
            )
            if self.advisory_order != ordered or any(
                s.rank != ordered.index(s.candidate_id) + 1 for s in r.scores
            ):
                raise ValueError("ADVISOR_RANK_MISMATCH")
            if len(set(r.failure_ranking)) != len(r.failure_ranking) or not set(
                r.failure_ranking
            ) <= {f.kind for f in self.context.failures}:
                raise ValueError("ADVISOR_FAILURE_EVIDENCE_MISMATCH")
        return self

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))
