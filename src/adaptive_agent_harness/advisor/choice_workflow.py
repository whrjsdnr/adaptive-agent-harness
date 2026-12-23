"""Receipt ingestion into existing ReasoningSupport without another model execution."""

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.decision_advisor import AdvisorConfiguration, AdvisorRecord
from adaptive_agent_harness.contracts.laya_worker import WorkerReceipt
from adaptive_agent_harness.contracts.personal_laya import PersonalLayaChoiceRequest
from adaptive_agent_harness.contracts.reasoning_support import ReasoningSupport

from .adapters import DisabledAdapter, response_from_receipt
from .laya_choice import validate_choice_binding
from .reasoning import reasoning_support
from .service import DecisionAdvisorService, policy_hash


def completed_choice_support(
    request: PersonalLayaChoiceRequest, receipt: WorkerReceipt, configuration: AdvisorConfiguration
) -> tuple[AdvisorRecord, ReasoningSupport]:
    request = PersonalLayaChoiceRequest.model_validate_json(request.model_dump_json())
    if (
        receipt.request_sha256 != request.digest
        or configuration.backend != "LAYA"
        or configuration.mode != "ADVISORY"
        or configuration.reviewed_policy_sha256 != policy_hash()
        or configuration.model != request.plan.model
    ):
        raise ValueError("CHOICE_RECEIPT_SCOPE_CHANGED")
    response = response_from_receipt(receipt, request.context)
    if response.choice_signal is None or receipt.output.model_binding is None:
        raise ValueError("CHOICE_COMPLETED_EVIDENCE_MISSING")
    validate_choice_binding(request.context, request.plan.model, response.choice_signal)
    if {(f.path, f.size_bytes, f.sha256) for f in receipt.output.model_binding.files} != {
        (f.path, f.size_bytes, f.sha256) for f in request.plan.model_files
    }:
        raise ValueError("CHOICE_MODEL_BINDING_CHANGED")

    class CompletedSignals(DisabledAdapter):
        configuration_sha256 = content_hash(configuration.model_dump(mode="json"))

        def evaluate_candidates(self, context):
            if context.digest != request.context.digest:
                raise ValueError("CHOICE_CONTEXT_CHANGED")
            return response

    record = DecisionAdvisorService(configuration, adapter=CompletedSignals()).evaluate_candidates(
        request.context
    )
    support = reasoning_support(record, configuration)
    if record.status != "ADVISORY" or support is None or support.choice_signal is None:
        raise ValueError("CHOICE_REASONING_SUPPORT_UNAVAILABLE")
    return record, support
