"""Static installation review proposals, never exception grants or execution authority."""

from typing import Literal, Self

from pydantic import Field, model_validator

from .base import SHA256, Contract, Fact, content_hash
from .environment import WheelArtifact
from .harness import HostPath, SafeText
from .installation import StartupDiagnosticBinding
from .wheel_policy import CredentialContentReview


class CredentialApprovalCandidate(Contract):
    review: CredentialContentReview
    review_sha256: SHA256
    environment_sha256: SHA256
    installation_context_sha256: SHA256
    decision: Literal["PENDING_HUMAN_APPROVAL"] = "PENDING_HUMAN_APPROVAL"
    installation_authorized: Literal[False] = False
    invalidated_by: tuple[SafeText, ...] = (
        "Wheel/member/rule/match/scanner/environment or installation-context change",
        "Explicit rejection, expiry or revocation at the trusted operator boundary",
    )
    # The operator must supply approver/expiry; this candidate has neither authority nor a token.
    approval_expiry_required: Literal[True] = True

    @model_validator(mode="after")
    def exact_false_positive(self) -> Self:
        if self.review.classification != "FALSE_POSITIVE":
            raise ValueError("ONLY_REVIEWED_FALSE_POSITIVE_CAN_BE_PROPOSED")
        if self.review_sha256 != content_hash(self.review.model_dump(mode="json")):
            raise ValueError("CREDENTIAL_REVIEW_HASH_MISMATCH")
        return self


class PthApplicationCandidate(Contract):
    diagnostic: StartupDiagnosticBinding
    proposed_environment_sha256: SHA256
    proposed_installation_context_sha256: SHA256
    matching_input_hashes: bool
    context_differences: tuple[SafeText, ...]
    applicable_scope: Literal["HISTORICAL_EXPLICIT_SITE_ADDSITEDIR_ONLY"] = (
        "HISTORICAL_EXPLICIT_SITE_ADDSITEDIR_ONLY"
    )
    proposed_scope: Literal["NEW_FINAL_ENVIRONMENT_STARTUP_VALIDATION_REQUIRED"] = (
        "NEW_FINAL_ENVIRONMENT_STARTUP_VALIDATION_REQUIRED"
    )
    decision: Literal["PENDING_HUMAN_APPROVAL"] = "PENDING_HUMAN_APPROVAL"
    installation_authorized: Literal[False] = False


class InstallationWheelReview(Contract):
    wheel: WheelArtifact
    archive_path: HostPath
    declared_unpacked_bytes: int = Field(ge=0)
    wheel_metadata_sha256: SHA256
    active_dependencies: tuple[SafeText, ...]
    startup_members: tuple[SafeText, ...] = ()
    layout_members_requiring_review: tuple[SafeText, ...] = ()


class InstallationBatch(Contract):
    index: int = Field(ge=1)
    names: tuple[SafeText, ...] = Field(min_length=1)
    requirements_lock: str = Field(min_length=1, max_length=65536)
    argv: tuple[SafeText, ...]
    dependency_prefix_closed: Literal[True] = True
    execution_authorized: Literal[False] = False


class InstallationCapacity(Contract):
    wheel_archive_bytes: int = Field(ge=0)
    wheel_declared_unpacked_bytes: int = Field(ge=0)
    fixture_scaffold_bytes: Fact[int]
    temporary_allowance_bytes: int = Field(ge=0)
    safety_margin_bytes: int = Field(ge=0)
    estimated_minimum_output_bytes: int = Field(gt=0)
    proposed_tmpfs_bytes: int = Field(gt=0)
    minimum_installer_ram_budget_bytes: int = Field(gt=0)
    original_output_sufficient: bool
    installed_soc_bytes: Fact[int] = Field(default_factory=Fact)
    installer_peak_ram_bytes: Fact[int] = Field(default_factory=Fact)
    temporary_bytes: Fact[int] = Field(default_factory=Fact)
    estimation_policy: SafeText
    # The estimate is not an upper bound; enforced quota/cleanup must still fail closed.
    guaranteed_sufficient: Literal[False] = False
