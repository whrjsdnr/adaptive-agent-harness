"""One synthetic Personal trial; not a managed cost policy or reusable session grant."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime

from .base import SHA256, Contract, content_hash
from .llm import PaidModelReview


class PersonalLLMTrial(Contract):
    operation: Literal["PERSONAL_OPENAI_SINGLE_TRIAL"] = "PERSONAL_OPENAI_SINGLE_TRIAL"
    cost_policy: Literal["USER_ASSUMES_ACTUAL_COST_NO_INVOICE_CEILING"] = (
        "USER_ASSUMES_ACTUAL_COST_NO_INVOICE_CEILING"
    )
    provider: Literal["openai"] = "openai"
    model: Literal["gpt-5.4-mini"] = "gpt-5.4-mini"
    endpoint: Literal["https://api.openai.com/v1/responses"] = "https://api.openai.com/v1/responses"
    method: Literal["POST"] = "POST"
    body_sha256: Literal["e9fcfb6a403351e11e5ea6e926a2534329ff84ced4e264d94ea63d6044a000fa"] = (
        "e9fcfb6a403351e11e5ea6e926a2534329ff84ced4e264d94ea63d6044a000fa"
    )
    body_bytes: Literal[283] = 283
    input_token_upper_bound: Literal[400000] = 400000
    max_output_tokens: Literal[128] = 128
    timeout_seconds: Literal[30] = 30
    max_response_bytes: Literal[65536] = 65536
    max_attempts: Literal[1] = 1
    retries: Literal[0] = 0
    tools_allowed: Literal[False] = False
    approval_id: UUID
    expires_at: AwareDatetime
    price_review: PaidModelReview
    implementation_sha256: SHA256
    policy_sha256: SHA256
    output_root: str

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))
