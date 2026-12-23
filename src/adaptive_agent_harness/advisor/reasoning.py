"""Privacy-reviewed projection for a separately CONNECT-approved LLM continuation."""

import json

from adaptive_agent_harness.contracts.decision_advisor import AdvisorConfiguration, AdvisorRecord
from adaptive_agent_harness.contracts.reasoning_support import ReasoningScore, ReasoningSupport

from .service import DecisionAdvisorService


def reasoning_support(
    record: AdvisorRecord, configuration: AdvisorConfiguration
) -> ReasoningSupport | None:
    record = DecisionAdvisorService(configuration).restore(record)
    if record.status == "DISABLED" or record.context.task == "FAILURE_CAUSE":
        return None
    # Preserve the legacy adapter's exact numeric value, not a calibration or probability conversion.
    result = ReasoningSupport(
        objective=record.context.objective,
        choice_signal=record.response.choice_signal if record.response else None,
        scoring=record.context.scoring,
        benchmark=record.context.benchmark if record.context.scoring else (),
        relative_preference=record.advisory_order if record.context.scoring else (),
        status=record.status,
        input_evidence_sha256=record.input_sha256,
        record_sha256=record.digest,
        model=configuration.model,
        evaluated_at=record.created_at,
        comparison_set=record.core_order,
        core_constraints=record.context.candidates,
        evaluation_conditions=record.context.hardware,
        worker_evidence=record.response.worker_evidence if record.response else None,
        scores=tuple(
            ReasoningScore(
                candidate_id=s.candidate_id,
                raw_score=s.raw_score if s.raw_score is not None else s.score,
                score_type=s.score_type,
            )
            for s in record.response.scores
        )
        if record.response
        else (),
    )
    from adaptive_agent_harness.llm.privacy import redact

    raw = json.dumps(result.model_dump(mode="json"), ensure_ascii=False)
    if redact(raw) != raw:
        raise ValueError("REASONING_PRIVACY_REJECTED")
    return result
