"""Untrusted structured proposals, exact confirmation, atomic existing Preparation update."""

import json
import re
from typing import TYPE_CHECKING

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.contracts.preparation import (
    NaturalPreparationResponse,
    NaturalPreparationReview,
    PreparationAnswer,
)

from .preparation import hardware_fingerprint
from .privacy import redact
from .providers import validate_structured
from .session import policy_hash

if TYPE_CHECKING:
    from .orchestrator import InteractiveOrchestrator
    from .preparation import PreparationAssistant

FIELDS = [
    "cpu",
    "ram",
    "entrypoint",
    "image",
    "python",
    "gpu",
    "paths",
    "network",
    "credentials",
    "installation",
    "readonly",
]
SCHEMA = {
    "type": "object",
    "properties": {
        "proposals": {
            "type": "array",
            "minItems": 1,
            "maxItems": 11,
            "items": {
                "type": "object",
                "properties": {
                    "field_id": {"type": "string", "enum": FIELDS},
                    "value": {"type": "string", "minLength": 1, "maxLength": 512},
                    "source": {"type": "string", "enum": ["LLM_PROPOSED"]},
                },
                "required": ["field_id", "value", "source"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["proposals"],
    "additionalProperties": False,
}


def validated_answers(
    assistant: "PreparationAssistant", proposals: NaturalPreparationResponse
) -> tuple[PreparationAnswer, ...]:
    values = {p.field_id: p.value for p in proposals.proposals}
    if any(redact(v, include_paths=False) != v for v in values.values()):
        raise ValueError("PREPARATION_SENSITIVE_PROPOSAL_DENIED")
    if ("cpu" in values) != ("ram" in values):
        raise ValueError("PREPARATION_CPU_RAM_PAIR_REQUIRED")
    if "cpu" in values:
        cpu, ram = values.pop("cpu"), values.pop("ram")
        if not re.fullmatch(r"\d+(?:\.\d+)?", cpu) or not re.fullmatch(
            r"\d+(?:\.\d+)?\s*(?:MiB|GiB|MB|GB)", ram
        ):
            raise ValueError("PREPARATION_AMBIGUOUS_RESOURCE_UNIT")
        values["resources"] = f"CPU {cpu} RAM {ram}"
    answers = []
    for field, value in values.items():
        assistant.validate_answer(field, value)
        answers.append(PreparationAnswer(field_id=field, value=value, origin="HUMAN"))
    return tuple(answers)


class NaturalPreparationParser:
    def __init__(
        self, assistant: "PreparationAssistant", orchestrator: "InteractiveOrchestrator"
    ) -> None:
        self.assistant, self.orchestrator = assistant, orchestrator
        if assistant.session is not orchestrator.session:
            raise ValueError("PREPARATION_SESSION_MISMATCH")

    def propose(self, prompt: str) -> dict:
        a = self.assistant
        a.verify()
        if a.state.status != "NEEDS_INPUT":
            raise ValueError("PREPARATION_TRANSITION_DENIED")
        draft_hash = content_hash(a.state.draft.model_dump(mode="json"))
        h = a.tools.host.hardware.resources
        response, request_hash = self.orchestrator.structured_preparation(
            prompt,
            SCHEMA,
            {
                "cpu_capacity": h.cpu_cores.value,
                "ram_capacity_bytes": h.ram_bytes.value,
            },
        )
        a.verify()
        if draft_hash != content_hash(a.state.draft.model_dump(mode="json")):
            raise ValueError("PREPARATION_CONTEXT_CHANGED")
        # Validate even injected test/custom providers; no reliance on provider promises.
        raw = json.loads(response.text)
        validate_structured(raw, SCHEMA)
        proposals = NaturalPreparationResponse.model_validate(raw)
        validated_answers(a, proposals)
        c = self.orchestrator.provider.configuration
        review = NaturalPreparationReview(
            proposals=proposals,
            source_sha256=a.tools._source,
            hardware_sha256=hardware_fingerprint(a.tools),
            draft_sha256=draft_hash,
            policy_sha256=policy_hash(),
            provider=c.provider,
            model=c.model,
            request_sha256=request_hash,
        )
        a.session.event(
            "OPEN", content_hash(review.model_dump(mode="json")), preparation_proposal=review
        )
        return self.review()

    def review(self) -> dict:
        a = self.assistant
        a.verify()
        p = a.session.state.preparation_proposal
        if p is None or p.status != "PENDING":
            raise ValueError("PREPARATION_PROPOSAL_NOT_PENDING")
        if (
            p.source_sha256 != a.tools._source
            or p.hardware_sha256 != hardware_fingerprint(a.tools)
            or p.draft_sha256 != content_hash(a.state.draft.model_dump(mode="json"))
            or p.policy_sha256 != policy_hash()
        ):
            raise ValueError("PREPARATION_PROPOSAL_STALE")
        answers = validated_answers(a, p.proposals)
        return {
            "operation": "APPLY_NATURAL_PREPARATION",
            "proposal": p.model_dump(mode="json"),
            "validated_values": {
                v.field_id: a.validate_answer(v.field_id, v.value) for v in answers
            },
            "execution_authority": False,
            "artifact_write_authority": False,
        }

    def confirm(self, review: dict, approval: IntegrationApproval) -> None:
        fresh = self.review()
        if content_hash(fresh) != content_hash(review):
            raise ValueError("PREPARATION_PROPOSAL_CHANGED")
        approval.require(IntegrationAction.TOOL, content_hash(fresh))
        p = self.assistant.session.state.preparation_proposal
        self.assistant.apply_answers(
            validated_answers(self.assistant, p.proposals),
            preparation_proposal=p.model_copy(update={"status": "CONFIRMED"}),
            approval=content_hash(approval.model_dump(mode="json")),
            approval_reference=approval.approval_id,
        )

    def dismiss(self) -> None:
        p = self.assistant.session.state.preparation_proposal
        if p is not None and p.status == "PENDING":
            self.assistant.session.event(
                "DENIED",
                content_hash(p.model_dump(mode="json")),
                preparation_proposal=p.model_copy(update={"status": "DISMISSED"}),
            )
