"""Two fixed synthetic capabilities; no Tool or Preparation mutation authority."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, model_validator

from .base import SHA256, Contract, content_hash
from .llm import PaidModelReview


class CapabilityTrialPlan(Contract):
    operation: Literal["PERSONAL_OPENAI_CAPABILITY_TRIAL"] = "PERSONAL_OPENAI_CAPABILITY_TRIAL"
    cost_policy: Literal["USER_ASSUMES_ACTUAL_COST_NO_INVOICE_CEILING"] = (
        "USER_ASSUMES_ACTUAL_COST_NO_INVOICE_CEILING"
    )
    approval_id: UUID
    expires_at: AwareDatetime
    price_review: PaidModelReview
    implementation_sha256: SHA256
    request_sha256: tuple[SHA256] | tuple[SHA256, SHA256]
    cases: tuple[Literal["structured", "function"], ...] = ("structured", "function")
    output_root: str
    max_requests: Literal[1, 2] = 2
    tool_executions: Literal[0] = 0
    retries: Literal[0] = 0

    @model_validator(mode="after")
    def exact_case_scope(self):
        if self.cases not in (("structured",), ("function",), ("structured", "function")) or not (
            len(self.cases) == self.max_requests == len(self.request_sha256)
        ):
            raise ValueError("CAPABILITY_CASE_SCOPE_INVALID")
        return self

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))
