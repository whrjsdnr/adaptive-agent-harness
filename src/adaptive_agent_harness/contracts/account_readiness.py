"""Minimal account query scope; no inference or runtime authority."""

from typing import Literal

from pydantic import AwareDatetime

from .base import SHA256, Contract, content_hash


class AccountQueryPlan(Contract):
    operation: Literal["OPENROUTER_ACCOUNT_READINESS"] = "OPENROUTER_ACCOUNT_READINESS"
    endpoint: Literal["https://openrouter.ai/api/v1/key"] = "https://openrouter.ai/api/v1/key"
    method: Literal["GET"] = "GET"
    timeout_seconds: Literal[10] = 10
    max_response_bytes: Literal[65536] = 65536
    max_requests: Literal[1] = 1
    retry: Literal[0] = 0
    implementation_sha256: SHA256
    output_path: str
    expires_at: AwareDatetime

    @property
    def digest(self):
        return content_hash(self.model_dump(mode="json"))
