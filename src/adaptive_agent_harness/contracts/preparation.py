"""Human preparation drafts are not runtime approvals or verified requirements."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract

PreparationStatus = Literal[
    "DISCOVERING",
    "NEEDS_INPUT",
    "VALIDATING",
    "READY_FOR_REVIEW",
    "USER_APPROVED",
    "MATERIALIZED",
    "BLOCKED",
    "CONFLICT",
    "CANCELLED",
    "EXPIRED",
]


class PreparationEvidence(Contract):
    evidence_id: str
    source_hash: SHA256
    source_file: str | None = None
    source_location: str | None = None
    source_file_hash: SHA256 | None = None
    kind: Literal["STATIC_OBSERVED", "DECLARED", "INFERRED", "UNKNOWN"]


class PreparationCandidate(Contract):
    value: str = Field(max_length=4096)
    evidence_id: str
    confidence: Literal["STATIC", "DECLARED", "INFERRED", "UNKNOWN"]


class PreparationField(Contract):
    field_id: str
    name: str
    candidates: tuple[PreparationCandidate, ...] = ()
    value: str | None = None
    source_hash: SHA256
    evidence_id: str | None = None
    confidence: Literal["STATIC", "DECLARED", "INFERRED", "UNKNOWN"] = "UNKNOWN"
    status: Literal[
        "STATIC_OBSERVED", "DECLARED", "INFERRED", "USER_CONFIRMED", "UNKNOWN", "CONFLICT"
    ] = "UNKNOWN"
    user_confirmed: bool = False
    unknown_reason: str | None = "Human confirmation required"

    @model_validator(mode="after")
    def confirmation_consistent(self):
        if self.user_confirmed != (self.status == "USER_CONFIRMED"):
            raise ValueError("PREPARATION_CONFIRMATION_INCONSISTENT")
        if self.user_confirmed and (self.value is None or self.unknown_reason is not None):
            raise ValueError("PREPARATION_CONFIRMED_VALUE_REQUIRED")
        return self


class PreparationQuestion(Contract):
    field_id: str
    prompt: str
    candidates: tuple[PreparationCandidate, ...] = ()
    defer_allowed: Literal[True] = True


class PreparationAnswer(Contract):
    field_id: str
    value: str = Field(max_length=4096)
    origin: Literal["HUMAN", "LLM"] = "LLM"


class PreparationValidationResult(Contract):
    status: Literal["READY_FOR_REVIEW", "BLOCKED", "CONFLICT"]
    blockers: tuple[str, ...] = ()
    execution_authority: Literal[False] = False


class PreparationDraft(Contract):
    session_id: UUID = Field(default_factory=uuid4)
    project_reference: str
    source_hash: SHA256
    hardware_fingerprint: SHA256
    fields: tuple[PreparationField, ...]
    evidence: tuple[PreparationEvidence, ...] = ()


class PreparationSessionState(Contract):
    draft: PreparationDraft
    status: PreparationStatus = "DISCOVERING"
    expires_at: AwareDatetime
    validation: PreparationValidationResult | None = None
    approval_sha256: SHA256 | None = None
    review_sha256: SHA256 | None = None


class NaturalPreparationProposal(Contract):
    field_id: Literal[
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
    value: str = Field(strict=True, min_length=1, max_length=512)
    source: Literal["LLM_PROPOSED"] = "LLM_PROPOSED"


class NaturalPreparationResponse(Contract):
    proposals: tuple[NaturalPreparationProposal, ...] = Field(min_length=1, max_length=11)

    @model_validator(mode="after")
    def unique_fields(self):
        if len({p.field_id for p in self.proposals}) != len(self.proposals):
            raise ValueError("PREPARATION_DUPLICATE_PROPOSAL")
        return self


class NaturalPreparationReview(Contract):
    proposals: NaturalPreparationResponse
    source_sha256: SHA256
    hardware_sha256: SHA256
    draft_sha256: SHA256
    policy_sha256: SHA256
    provider: str
    model: str
    request_sha256: SHA256
    status: Literal["PENDING", "CONFIRMED", "DISMISSED"] = "PENDING"
    execution_authority: Literal[False] = False
