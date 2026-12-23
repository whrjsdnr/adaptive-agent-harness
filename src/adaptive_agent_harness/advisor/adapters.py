"""No torch/laya import, model download or inference exists in Phase 10A adapters."""

from collections.abc import Mapping
from typing import Protocol
from uuid import UUID

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.decision_advisor import (
    AdvisorInput,
    AdvisorModel,
    AdvisorResponse,
    CandidateScore,
)
from adaptive_agent_harness.contracts.laya_worker import WorkerReceipt

MOCK_MODEL = AdvisorModel(
    model_id="mock/laya-fixture",
    revision="fixture-v1",
    weights_sha256=content_hash({"fixture": "AAH_LAYA_MOCK_V1"}),
)


class AdvisorUnavailable(RuntimeError):
    pass


class DecisionAdvisor(Protocol):
    """Compatibility name for a ReasoningSupport signal source, never a decision maker."""

    def evaluate_candidates(self, context: AdvisorInput) -> AdvisorResponse: ...
    def score_compatibility(self, context: AdvisorInput) -> AdvisorResponse: ...
    def classify_failure(self, context: AdvisorInput) -> AdvisorResponse: ...
    def close(self) -> None: ...


class DisabledAdapter:
    def evaluate_candidates(self, context: AdvisorInput) -> AdvisorResponse:
        raise AdvisorUnavailable("MODEL_EXECUTION_NOT_APPROVED")

    score_compatibility = evaluate_candidates
    classify_failure = evaluate_candidates

    def close(self) -> None:
        pass


class MockAdapter:
    """Fixed synthetic scores exercise contracts; not actual Laya judgments."""

    def __init__(self, scores: Mapping[UUID, float] | None = None):
        self.scores, self.calls, self.closed = scores, 0, False

    def evaluate_candidates(self, context: AdvisorInput) -> AdvisorResponse:
        if self.closed:
            raise AdvisorUnavailable("MODEL_EXECUTION_NOT_APPROVED")
        self.calls += 1
        values = {
            c.candidate_id: (
                self.scores[c.candidate_id]
                if self.scores is not None
                else (i + 1) / len(context.candidates)
            )
            for i, c in enumerate(context.candidates)
        }
        ordered = sorted(values, key=lambda k: (-values[k], str(k)))
        return AdvisorResponse(
            input_sha256=context.digest,
            model=MOCK_MODEL,
            scores=tuple(
                CandidateScore(candidate_id=k, score=values[k], rank=ordered.index(k) + 1)
                for k in values
            ),
            failure_ranking=tuple(dict.fromkeys(f.kind for f in context.failures)),
        )

    score_compatibility = evaluate_candidates
    classify_failure = evaluate_candidates

    def close(self) -> None:
        self.closed = True


class LayaAdapter(DisabledAdapter):
    """Lazy authorized worker boundary. Default construction remains unavailable."""

    def __init__(self, *, executor=None, request=None, approval=None, configuration=None):
        self.executor, self.request, self.approval = executor, request, approval
        self.configuration_sha256 = None
        if executor is not None:
            from .service import policy_hash

            if (
                request is None
                or approval is None
                or configuration is None
                or configuration.backend != "LAYA"
                or configuration.mode != "ADVISORY"
                or configuration.reviewed_policy_sha256 != policy_hash()
                or content_hash(configuration.model.model_dump(mode="json"))
                != content_hash(request.plan.model.model_dump(mode="json"))
                or request.plan.timeout_seconds > configuration.timeout_seconds
                or executor.ram_budget(request) > configuration.memory_budget_bytes
            ):
                raise ValueError("LAYA_WORKER_CONFIGURATION_MISMATCH")
            self.configuration_sha256 = content_hash(configuration.model_dump(mode="json"))

    def evaluate_candidates(self, context: AdvisorInput) -> AdvisorResponse:
        if self.executor is None:
            return super().evaluate_candidates(context)
        if context.digest != self.request.context.digest:
            raise ValueError("LAYA_WORKER_INPUT_CHANGED")
        receipt = self.executor.run(self.request, self.approval)
        if receipt.status != "SUCCESS":
            if receipt.worker_status == "OOM":
                raise MemoryError()
            if receipt.worker_status == "TIMEOUT":
                raise TimeoutError()
            if receipt.worker_status == "MODEL_MISSING":
                raise ModuleNotFoundError()
            raise AdvisorUnavailable("WORKER_UNAVAILABLE")
        return response_from_receipt(receipt, context)

    score_compatibility = evaluate_candidates


def response_from_receipt(receipt: WorkerReceipt, context: AdvisorInput) -> AdvisorResponse:
    """Pure projection of an already completed worker; never authorizes or launches one."""
    from adaptive_agent_harness.contracts.laya_worker import WorkerOutput

    receipt = WorkerReceipt.model_validate_json(receipt.model_dump_json())
    if (
        receipt.status != "SUCCESS"
        or not receipt.cleanup_confirmed
        or receipt.reservation_held
        or receipt.input_sha256 != context.digest
        or not isinstance(receipt.output, WorkerOutput)
    ):
        raise ValueError("LAYA_COMPLETED_RECEIPT_INVALID")
    from adaptive_agent_harness.contracts.decision_advisor import WorkerObservation

    scores = receipt.output.scores
    ordered = sorted(scores, key=lambda s: (-s.raw_score, str(s.candidate_id)))
    return AdvisorResponse(
        input_sha256=context.digest,
        model=receipt.model,
        choice_signal=receipt.output.choice_signal,
        scores=tuple(
            CandidateScore(
                candidate_id=s.candidate_id,
                score=s.raw_score,
                raw_score=s.raw_score,
                score_type=s.score_type,
                rank=next(i + 1 for i, v in enumerate(ordered) if v.candidate_id == s.candidate_id),
            )
            for s in scores
        ),
        worker_evidence=WorkerObservation(
            receipt_sha256=content_hash(receipt.model_dump(mode="json")),
            input_sha256=context.digest,
            model_sha256=receipt.model.weights_sha256,
            elapsed_ms=receipt.elapsed_ms,
        ),
    )
