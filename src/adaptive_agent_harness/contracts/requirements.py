"""Source-bound static observations, never execution or connection authority."""

from enum import StrEnum
from typing import TYPE_CHECKING, Literal, Self

if TYPE_CHECKING:
    from .profiles import AgentProfile
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from .base import SHA256, Contract, Fact, Text


class RequirementType(StrEnum):
    RUNTIME = "RUNTIME"
    ENTRYPOINT = "ENTRYPOINT"
    DEPENDENCY = "DEPENDENCY"
    ENVIRONMENT = "ENVIRONMENT"
    CONFIGURATION = "CONFIGURATION"
    DATA_INPUT = "DATA_INPUT"
    DATA_OUTPUT = "DATA_OUTPUT"
    DATA_PIPELINE = "DATA_PIPELINE"
    EXTERNAL_API = "EXTERNAL_API"
    EXTERNAL_SERVICE = "EXTERNAL_SERVICE"
    TOOL = "TOOL"
    FILESYSTEM = "FILESYSTEM"
    NETWORK = "NETWORK"
    CPU = "CPU"
    MEMORY = "MEMORY"
    GPU = "GPU"
    PERSISTENCE = "PERSISTENCE"
    BACKGROUND_TASK = "BACKGROUND_TASK"
    MODEL_ARTIFACT = "MODEL_ARTIFACT"
    LOG_OUTPUT = "LOG_OUTPUT"


class SourceLocation(Contract):
    line: int | None = Field(default=None, ge=1)
    column: int | None = Field(default=None, ge=0)
    selector: Text | None = None

    @field_validator("selector")
    @classmethod
    def safe_selector(cls, value):
        if value is not None:
            from .harness import reject_sensitive_text

            if len(value) > 512:
                raise ValueError("SOURCE_SELECTOR_LIMIT")
            return reject_sensitive_text(value)
        return value

    @model_validator(mode="after")
    def location_present(self) -> Self:
        if self.line is None and self.selector is None:
            raise ValueError("SOURCE_LOCATION_REQUIRED")
        return self


class RequirementEvidence(Contract):
    requirement_id: UUID
    requirement_type: RequirementType
    source_file: Text | None = None
    source_location: SourceLocation | None = None
    source_sha256: SHA256 | None = None
    evidence_type: Literal["STATIC", "DECLARED", "UNVERIFIED"]
    confidence: Literal["HIGH", "MEDIUM", "UNKNOWN"]
    verification_status: Literal["STATIC_OBSERVED", "INFERRED", "DECLARED", "UNKNOWN"]
    name: Text | None = None
    value: Text | None = None
    # A read/call/import site is not proof it is needed or reachable at runtime.
    required: Fact[bool] = Field(default_factory=Fact)
    reason: Literal[
        "DECLARATION",
        "SYNTAX_OBSERVED",
        "RUNTIME_MEANING_UNCONFIRMED",
        "NO_STATIC_EVIDENCE",
        "DYNAMIC_OR_UNSUPPORTED",
        "SENSITIVE_REFERENCE_OMITTED",
    ]

    @field_validator("source_file")
    @classmethod
    def relative_source(cls, value):
        if value is not None:
            from .harness import relative_source_path

            return relative_source_path(value)
        return value

    @field_validator("name", "value")
    @classmethod
    def safe_text(cls, value):
        if value is not None:
            from .harness import reject_sensitive_text

            if len(value) > 512:
                raise ValueError("REQUIREMENT_TEXT_LIMIT")
            return reject_sensitive_text(value)
        return value

    @model_validator(mode="after")
    def uncertainty(self) -> Self:
        expected = {
            "STATIC_OBSERVED": "STATIC",
            "INFERRED": "STATIC",
            "DECLARED": "DECLARED",
            "UNKNOWN": "UNVERIFIED",
        }
        if self.evidence_type != expected[self.verification_status]:
            raise ValueError("REQUIREMENT_EVIDENCE_STATUS_MISMATCH")
        expected_confidence = {
            "STATIC_OBSERVED": "HIGH",
            "INFERRED": "MEDIUM",
            "DECLARED": "HIGH",
            "UNKNOWN": "UNKNOWN",
        }
        if self.confidence != expected_confidence[self.verification_status]:
            raise ValueError("REQUIREMENT_CONFIDENCE_STATUS_MISMATCH")
        if self.required.value is not None:
            raise ValueError("STATIC_REPORT_CANNOT_CONFIRM_RUNTIME_NECESSITY")
        if self.verification_status == "UNKNOWN" and (
            self.value is not None or self.confidence != "UNKNOWN"
        ):
            raise ValueError("UNKNOWN_REQUIRES_NULL_VALUE_AND_CONFIDENCE")
        if self.evidence_type == "STATIC" and (
            self.source_file is None or self.source_location is None
        ):
            raise ValueError("STATIC_EVIDENCE_REQUIRES_LOCATION")
        if (self.source_file is None) != (self.source_sha256 is None):
            raise ValueError("SOURCE_HASH_BINDING_REQUIRED")
        if self.source_file is None and self.source_location is not None:
            raise ValueError("LOCATION_WITHOUT_SOURCE")
        return self


class RequirementAnalysis(Contract):
    agent_id: UUID
    agent_source_sha256: SHA256
    profile_sha256: SHA256
    analyzed_files: dict[Text, SHA256]
    requirements: tuple[RequirementEvidence, ...] = Field(max_length=10000)
    data_requirement_sha256: SHA256 | None = None
    scope: Literal["STATIC_ONLY_NO_EXECUTION"] = "STATIC_ONLY_NO_EXECUTION"
    execution_verified: Literal[False] = False

    @field_validator("analyzed_files")
    @classmethod
    def relative_files(cls, value):
        from .harness import relative_source_path

        for path in value:
            relative_source_path(path)
        return value

    @model_validator(mode="after")
    def bound_sources(self) -> Self:
        ids = [item.requirement_id for item in self.requirements]
        if len(ids) != len(set(ids)):
            raise ValueError("DUPLICATE_REQUIREMENT_ID")
        if any(
            item.source_file is not None
            and self.analyzed_files.get(item.source_file) != item.source_sha256
            for item in self.requirements
        ):
            raise ValueError("REQUIREMENT_SOURCE_HASH_MISMATCH")
        return self

    def of_type(self, kind: RequirementType) -> tuple[RequirementEvidence, ...]:
        return tuple(item for item in self.requirements if item.requirement_type == kind)

    @property
    def connections(self) -> tuple[RequirementEvidence, ...]:
        kinds = {
            RequirementType.DATA_INPUT,
            RequirementType.DATA_OUTPUT,
            RequirementType.DATA_PIPELINE,
            RequirementType.EXTERNAL_API,
            RequirementType.EXTERNAL_SERVICE,
            RequirementType.TOOL,
            RequirementType.MODEL_ARTIFACT,
            RequirementType.LOG_OUTPUT,
        }
        return tuple(item for item in self.requirements if item.requirement_type in kinds)


def requirement_analysis_for(agent: "AgentProfile") -> RequirementAnalysis:
    """Shared pure consumer view. Legacy profiles yield UNKNOWN, never inferred I/O."""
    from uuid import NAMESPACE_URL, uuid5

    from .base import content_hash
    from .profiles import AgentProfile

    agent = AgentProfile.model_validate_json(agent.model_dump_json())
    if agent.requirement_analysis is not None:
        return agent.requirement_analysis
    fingerprint = content_hash(agent.model_dump(mode="json", exclude={"requirement_analysis"}))
    return RequirementAnalysis(
        agent_id=agent.agent_id,
        agent_source_sha256=agent.source.content_sha256,
        profile_sha256=fingerprint,
        analyzed_files=agent.source.file_hashes,
        requirements=tuple(
            RequirementEvidence(
                requirement_id=uuid5(NAMESPACE_URL, fingerprint + ":" + kind),
                requirement_type=kind,
                evidence_type="UNVERIFIED",
                confidence="UNKNOWN",
                verification_status="UNKNOWN",
                reason="NO_STATIC_EVIDENCE",
            )
            for kind in RequirementType
        ),
    )
