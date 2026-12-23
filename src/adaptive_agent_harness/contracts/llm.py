"""Untrusted model messages and bounded local session metadata; no execution authority."""

from datetime import timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .decision_advisor import AdvisorConfiguration, AdvisorRecord
from .harness_workflow import HarnessWorkflowState
from .preparation import NaturalPreparationReview, PreparationSessionState

ProviderName = Literal["gemini", "openrouter", "groq", "ollama", "openai"]


class FreeModelReview(Contract):
    """Operator-reviewed evidence, not a billing guarantee or execution approval."""

    model: str = Field(pattern=r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+:free$")
    evidence_sha256: SHA256
    reviewed_at: AwareDatetime
    expires_at: AwareDatetime
    prompt_price: Decimal = Field(ge=0, le=0)
    completion_price: Decimal = Field(ge=0, le=0)
    request_price: Decimal = Field(ge=0, le=0)
    tools_supported: Literal[True]
    structured_output_supported: Literal[True]
    account_free_access_confirmed: Literal[True]
    # Remaining calls at review time; local budgets cannot track other clients.
    remaining_requests: int = Field(ge=1)

    @model_validator(mode="after")
    def bounded_review(self):
        if not timedelta(0) < self.expires_at - self.reviewed_at <= timedelta(hours=24):
            raise ValueError("FREE_MODEL_REVIEW_WINDOW_INVALID")
        return self


class PaidModelReview(Contract):
    """Expiring operator review of standard API prices; never an execution grant."""

    model: Literal["gpt-5.4-mini"] = "gpt-5.4-mini"
    evidence_sha256: SHA256
    reviewed_at: AwareDatetime
    expires_at: AwareDatetime
    input_usd_per_million: Decimal = Field(ge=Decimal("0.75"))
    output_usd_per_million: Decimal = Field(ge=Decimal("4.50"))
    max_request_usd: Decimal = Field(gt=0, le=10)

    @model_validator(mode="after")
    def window(self):
        if not timedelta(0) < self.expires_at - self.reviewed_at <= timedelta(hours=24):
            raise ValueError("PAID_MODEL_REVIEW_WINDOW_INVALID")
        return self


class LLMConfiguration(Contract):
    decision_advisor: AdvisorConfiguration | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    provider: ProviderName
    model: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_./:\-]+$")
    network_enabled: bool = False
    # Explicit operator declaration, not a platform guarantee about billing.
    free_usage_confirmed: bool = False
    # Empty by default: free suffix/router selection alone is not sufficient evidence.
    free_model_allowlist: tuple[FreeModelReview, ...] = Field(default=(), max_length=16)
    paid_model_review: PaidModelReview | None = None
    tools_supported: bool = False
    structured_output_supported: bool = False
    timeout_seconds: int = Field(default=30, ge=1, le=60)
    max_output_tokens: int = Field(default=1024, ge=1, le=4096)
    max_session_tokens: int = Field(default=32000, ge=1024, le=100000)
    max_daily_requests: int = Field(default=10, ge=1, le=100)
    max_steps: int = Field(default=8, ge=1, le=16)
    max_tool_calls: int = Field(default=12, ge=1, le=32)
    max_session_seconds: int = Field(default=300, ge=1, le=900)
    max_response_bytes: int = Field(default=262144, ge=1024, le=1048576)
    max_request_bytes: int = Field(default=32768, ge=1024, le=65536)


class SessionOpenScope(Contract):
    """Local session metadata only; never a tool, connection or publication grant."""

    operation: Literal["OPEN_INTERACTIVE_SESSION"] = "OPEN_INTERACTIVE_SESSION"
    session_path: str = Field(max_length=4096)
    project_reference: str = Field(max_length=4096)
    source_sha256: SHA256
    context_sha256: SHA256
    policy_sha256: SHA256
    configuration_sha256: SHA256
    provider: ProviderName
    model: str = Field(max_length=128)
    directory_device: int
    directory_inode: int
    directory_uid: int
    directory_mode: Literal["0700"] = "0700"
    sqlite_mode: Literal["0600"] = "0600"
    resume: bool = False
    review_tools_only: bool = False
    tool_scope: tuple[str, ...] | None = Field(default=None, max_length=16)
    request_budget_database: Literal["llm-request-budget.sqlite"] = "llm-request-budget.sqlite"
    tool_execution_authorized: Literal[False] = False
    network_authorized: Literal[False] = False
    package_publication_authorized: Literal[False] = False

    @model_validator(mode="after")
    def local_path(self):
        from pathlib import Path

        path = Path(self.session_path)
        if (
            not path.is_absolute()
            or ".." in path.parts
            or path.name in ("", ".", "state.sqlite", "llm-request-budget.sqlite")
        ):
            raise ValueError("SESSION_OPEN_PATH_INVALID")
        return self


class ModelToolCall(Contract):
    call_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_\-]+$")
    name: str = Field(min_length=1, max_length=80, pattern=r"^[a-z_]+$")
    arguments: dict = Field(default_factory=dict)


class ModelResponse(Contract):
    response_id: str | None = Field(default=None, pattern=r"^resp_[A-Za-z0-9_-]+$", max_length=256)
    text: str = Field(default="", max_length=262144)
    calls: tuple[ModelToolCall, ...] = Field(default=(), max_length=16)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    thinking_tokens: int | None = Field(default=None, ge=0)
    # Opaque function-call signatures are kept only in volatile conversation memory.
    continuation: dict | None = None
    verification: Literal["UNTRUSTED_MODEL_OUTPUT"] = "UNTRUSTED_MODEL_OUTPUT"


class DurableToolIntent(Contract):
    session_id: UUID
    call_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_\-]+$")
    tool_name: str = Field(pattern=r"^[a-z_]{1,80}$")
    arguments: dict = Field(default_factory=dict)
    arguments_sha256: SHA256
    schema_sha256: SHA256
    source_sha256: SHA256
    # Legacy intents without a context remain blocked; never infer the missing binding.
    context_sha256: SHA256 | None = None
    hardware_sha256: SHA256
    policy_sha256: SHA256
    provider: ProviderName
    model: str
    response_sha256: SHA256
    expires_at: AwareDatetime
    status: Literal["PENDING", "REVIEWED", "EXECUTED", "DENIED", "EXPIRED", "UNKNOWN"] = "PENDING"
    reserved: bool = False

    @model_validator(mode="after")
    def safe_arguments(self):
        from .base import content_hash

        # All current tools accept only {}. Do not persist arbitrary model values.
        if self.arguments or self.arguments_sha256 != content_hash({}):
            raise ValueError("DURABLE_ARGUMENTS_REJECTED")
        if self.expires_at <= self.created_at:
            raise ValueError("DURABLE_EXPIRY_INVALID")
        return self


class ToolInput(Contract):
    """Tools operate only on human-configured context; model cannot select host paths."""

    pass


class ToolResult(Contract):
    tool: str
    status: Literal["STATIC_VERIFIED", "UNKNOWN", "BLOCKED", "GENERATED", "MEASURED_REFERENCE"]
    evidence_sha256: SHA256
    data: dict
    execution_authority: Literal[False] = False


class SessionEvent(Contract):
    sequence: int = Field(ge=1)
    kind: Literal[
        "OPEN",
        "RESUME",
        "REQUEST",
        "RESPONSE",
        "TOOL_INTENT",
        "TOOL_RESULT",
        "DENIED",
        "ERROR",
        "DURABLE_TOOL",
        "ADVISOR",
    ]
    subject_sha256: SHA256
    approval_sha256: SHA256 | None = None
    result_sha256: SHA256 | None = None
    tool_name: str | None = Field(default=None, pattern=r"^[a-z_]{1,80}$")
    artifact_reference: str | None = Field(default=None, max_length=4096)
    approval_reference: UUID | None = None
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class SessionAudit(Contract):
    audit: tuple[SessionEvent, ...] = Field(default=(), max_length=4096)


class InteractiveSessionState(Contract):
    harness_workflow: HarnessWorkflowState | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    advisor_records: tuple[AdvisorRecord, ...] = Field(
        default=(), max_length=128, exclude_if=lambda v: not v
    )
    tool_intents: tuple[DurableToolIntent, ...] = Field(default=(), max_length=256)
    preparation: PreparationSessionState | None = None
    preparation_proposal: NaturalPreparationReview | None = None
    payload_kind: Literal["LLM_SESSION_V1"] = "LLM_SESSION_V1"
    session_id: UUID = Field(default_factory=uuid4)
    project_reference: str
    source_sha256: SHA256
    context_sha256: SHA256
    configuration: LLMConfiguration
    reports: SessionAudit = Field(default_factory=SessionAudit)
    daily_requests: dict[str, int] = Field(default_factory=dict, max_length=370)
    charged_tokens: int = Field(default=0, ge=0)
    usage_unknown: bool = False
    requests: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    elapsed_seconds: float = Field(default=0, ge=0)


class IncubationToolInput(Contract):
    """Human-supplied local references, never model tool arguments."""

    registration_file: str
    baseline_plan_file: str
    docker_sha256: SHA256
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    max_seconds: int = Field(default=360, ge=1, le=600)
    baseline_run_ids: tuple[UUID, ...] = Field(default=(), max_length=16)
    max_latency_seconds: float | None = Field(default=None, gt=0, le=600)


class LLMRequestLedger(Contract):
    payload_kind: Literal["LLM_BUDGET_V1"] = "LLM_BUDGET_V1"
    reports: SessionAudit = Field(default_factory=SessionAudit)
    daily_requests: dict[str, int] = Field(default_factory=dict, max_length=370)
