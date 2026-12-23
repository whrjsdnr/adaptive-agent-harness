"""Operator-supplied exact exceptions; none of these records executes a Wheel."""

from pathlib import PurePosixPath
from typing import Literal, Self
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

from packaging.tags import parse_tag
from packaging.utils import parse_wheel_filename
from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .harness import SafeText, SourcePath


class DistributionSourceApproval(Contract):
    approval_id: UUID = Field(default_factory=uuid4)
    approved_by: SafeText
    expires_at: AwareDatetime
    url: SafeText
    filename: SourcePath
    size_bytes: int = Field(gt=0, le=4 * 1024**3, strict=True)
    sha256: SHA256
    metadata_sha256: SHA256
    tags: tuple[SafeText, ...] = Field(min_length=1)
    method: Literal["GET"] = "GET"
    redirects: Literal[0] = 0

    @model_validator(mode="after")
    def exact_source(self) -> Self:
        url = urlsplit(self.url)
        path = unquote(url.path)
        if (
            url.scheme != "https"
            or url.netloc
            not in ("files.pythonhosted.org", "download.pytorch.org", "download-r2.pytorch.org")
            or url.query
            or url.fragment
            or ".." in PurePosixPath(path).parts
            or "\\" in path
            or PurePosixPath(path).name != self.filename
            or PurePosixPath(self.filename).name != self.filename
            or (url.netloc != "files.pythonhosted.org" and not path.startswith("/whl/"))
        ):
            raise ValueError("EXACT_HTTPS_DISTRIBUTION_SOURCE_REQUIRED")
        tags = set().union(*(parse_tag(t) for t in self.tags))
        if tags != parse_wheel_filename(self.filename)[3]:
            raise ValueError("SOURCE_APPROVAL_TAG_MISMATCH")
        return self


class PthAnalysis(Contract):
    path: SourcePath
    sha256: SHA256
    size_bytes: int = Field(ge=0)
    executable_lines: tuple[int, ...] = ()
    path_lines: tuple[int, ...] = ()
    syntax_errors: tuple[int, ...] = ()
    unsafe_paths: bool = False
    contains_code: bool
    # Raw code/environment/credentials are not copied into this contract.
    effect: Literal["EXECUTABLE_STARTUP_CODE", "PATH_CONFIGURATION", "EMPTY"]


class AcquiredDistributionEvidence(Contract):
    """A completed acquisition, never authorization for another network request."""

    url: SafeText
    filename: SourcePath
    size_bytes: int = Field(gt=0, le=4 * 1024**3)
    sha256: SHA256
    metadata_sha256: SHA256
    tags: tuple[SafeText, ...]
    review_sha256: SHA256
    receipt_sha256: SHA256
    scope: Literal["COMPLETED_ACQUISITION_ONLY"] = "COMPLETED_ACQUISITION_ONLY"


class PublicCertificateStaticApproval(Contract):
    """One public certificate bundle, read-only audit only; never installer authority."""

    decision: Literal["APPROVED"]
    approved_by: SafeText
    expires_at: AwareDatetime
    review_sha256: SHA256
    environment_sha256: SHA256
    name: Literal["certifi"] = "certifi"
    version: Literal["2026.10.23"] = "2026.10.23"
    filename: Literal["certifi-2026.10.23-py3-none-any.whl"] = "certifi-2026.10.23-py3-none-any.whl"
    wheel_sha256: Literal["e9b54de76e530bb6cf0ccd036787103acb58fd42ba930ea8bf948ddbaa2f61d1"] = (
        "e9b54de76e530bb6cf0ccd036787103acb58fd42ba930ea8bf948ddbaa2f61d1"
    )
    member_path: Literal["certifi/cacert.pem"] = "certifi/cacert.pem"
    member_sha256: Literal["2ef52ad56b4803e264045c915e55c236cbfa045b84b81efefc218a19eb44bd2b"] = (
        "2ef52ad56b4803e264045c915e55c236cbfa045b84b81efefc218a19eb44bd2b"
    )
    member_bytes: Literal[235863] = 235863
    certificate_blocks: Literal[118] = 118
    test_marker_path: Literal["certifi/tests/test_certify.py"] = "certifi/tests/test_certify.py"
    test_marker_sha256: Literal[
        "7c179d1edf37f7e912b133663735fb46c6338d5d0e5f8915d11c3bc287d227b8"
    ] = "7c179d1edf37f7e912b133663735fb46c6338d5d0e5f8915d11c3bc287d227b8"
    test_marker_bytes: Literal[467] = 467
    test_marker_mode: Literal[0o100755] = 0o100755
    scope: Literal["ONE_WHEEL_EXACT_PEM_AND_ONE_ASSERTION_STATIC_ONLY"] = (
        "ONE_WHEEL_EXACT_PEM_AND_ONE_ASSERTION_STATIC_ONLY"
    )
    installation_authorized: Literal[False] = False
    trust_store_modification_authorized: Literal[False] = False


class PthExceptionApproval(Contract):
    approval_id: UUID = Field(default_factory=uuid4)
    approved_by: SafeText
    expires_at: AwareDatetime
    decision: Literal["APPROVE", "REJECT"]
    distribution: SafeText
    version: SafeText
    wheel_sha256: SHA256
    path: SourcePath
    pth_sha256: SHA256
    analysis_sha256: SHA256
    runtime_sha256: SHA256
    allowed_effects: tuple[SafeText, ...] = Field(min_length=1)
    risks: tuple[SafeText, ...] = Field(min_length=1)
    scope: Literal["ONE_WHEEL_ONE_PTH_ONE_RUNTIME"] = "ONE_WHEEL_ONE_PTH_ONE_RUNTIME"
    startup_validation_required: Literal[True] = True


class PthStartupValidation(Contract):
    """Trusted observer evidence from a separately approved isolated startup trial."""

    approval_id: UUID
    wheel_sha256: SHA256
    pth_sha256: SHA256
    runtime_sha256: SHA256
    run_id: UUID
    report_sha256: SHA256
    evidence_reference: SafeText
    status: Literal["PASS", "FAIL", "UNKNOWN"]
    isolated: Literal[True] = True
    evidence: Literal["MEASURED"] = "MEASURED"


class CredentialMatch(Contract):
    """A rule location/hash, never the matched credential-shaped value."""

    rule_id: Literal[
        "credential-pattern-0",
        "credential-pattern-1",
        "credential-pattern-2",
        "credential-pattern-3",
        "credential-pattern-4",
        "credential-pattern-5",
        "credential-pattern-6",
    ]
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    line: int = Field(gt=0)
    matched_sha256: SHA256

    @model_validator(mode="after")
    def span(self) -> Self:
        if self.end <= self.start:
            raise ValueError("INVALID_CREDENTIAL_MATCH_SPAN")
        return self


class CredentialContentReview(Contract):
    distribution: SafeText
    version: SafeText
    wheel_sha256: SHA256
    member: SourcePath
    member_sha256: SHA256
    scanner_sha256: SHA256
    matches: tuple[CredentialMatch, ...] = Field(min_length=1)
    classification: Literal["FALSE_POSITIVE", "UNKNOWN", "CONFIRMED_SECRET"]
    rationale: SafeText
    evidence_reference: SafeText
    # This is a review, not an approval and never automatic install authority.
    installation_authorized: Literal[False] = False


class CredentialContentApproval(Contract):
    approval_id: UUID = Field(default_factory=uuid4)
    approved_by: SafeText
    expires_at: AwareDatetime
    decision: Literal["APPROVE", "REJECT"]
    review_sha256: SHA256
    environment_sha256: SHA256
    scope: Literal["ONE_WHEEL_ONE_MEMBER_EXACT_MATCHES_ONE_ENVIRONMENT"] = (
        "ONE_WHEEL_ONE_MEMBER_EXACT_MATCHES_ONE_ENVIRONMENT"
    )
    risk_acknowledgement: SafeText
