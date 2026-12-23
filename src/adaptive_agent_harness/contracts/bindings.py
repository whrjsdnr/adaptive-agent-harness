"""Capability-scoped local calls. Connection declarations are not call authority."""

from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import Field, model_validator

from .base import SHA256, Contract, content_hash
from .connections import ConnectionContract
from .data import DataSchema
from .integration import IntegrationAction, IntegrationApproval


class LocalToolCall(Contract):
    call_id: UUID = Field(default_factory=uuid4)
    connection: ConnectionContract
    operation: Literal["ARTIFACT_METADATA", "SERVICE_HEALTH"]
    resource_reference: str = Field(pattern=r"^resource://[A-Za-z0-9_-]{1,128}$")
    output_schema: DataSchema
    timeout_seconds: float = Field(default=1, gt=0, le=5)
    max_retries: Literal[0] = 0
    scope: Literal["TRUSTED_HOST_READ_ONLY_METADATA"] = "TRUSTED_HOST_READ_ONLY_METADATA"

    @property
    def digest(self):
        return content_hash(self.model_dump(mode="json"))

    @model_validator(mode="after")
    def capabilities(self) -> Self:
        c = self.connection
        if not c.specified or c.authentication_requirement.required.value is not False:
            raise ValueError("TOOL_CONNECTION_UNKNOWN_OR_AUTHENTICATION_REQUIRED")
        required = "METADATA" if self.operation == "ARTIFACT_METADATA" else "HEALTH"
        if required not in c.required_capabilities.value:
            raise ValueError("TOOL_CAPABILITY_NOT_DECLARED")
        if c.source_reference.value != self.resource_reference:
            raise ValueError("TOOL_RESOURCE_BINDING_MISMATCH")
        if c.data_schema_reference.value != content_hash(
            self.output_schema.model_dump(mode="json")
        ):
            raise ValueError("TOOL_SCHEMA_BINDING_MISMATCH")
        return self


class LocalToolReceipt(Contract):
    call_id: UUID
    call_sha256: SHA256
    approval_id: UUID
    approval_sha256: SHA256
    operation: Literal["ARTIFACT_METADATA", "SERVICE_HEALTH"]
    status: Literal["OK", "UNKNOWN", "ERROR", "TIMEOUT", "UNSUPPORTED"]
    artifact_sha256: SHA256 | None = None
    artifact_bytes: int | None = Field(default=None, ge=0)
    health: Literal["UNKNOWN", "AVAILABLE", "UNAVAILABLE"] = "UNKNOWN"
    declared_available: bool | None = None
    error_code: str | None = Field(default=None, pattern=r"^[A-Z_]{1,80}$")
    policy_changed: Literal[False] = False
    external_network_used: Literal[False] = False


def require_tool_approval(call: LocalToolCall, approval: IntegrationApproval) -> None:
    approval.require(IntegrationAction.TOOL, call.digest)
