"""Content-bound local Debian repository data, never installation authority."""

from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract


class DebianPackageLock(Contract):
    package: str = Field(pattern=r"^[a-z0-9][a-z0-9+.-]+$")
    version: str = Field(pattern=r"^[0-9][A-Za-z0-9.+:~\-]*$")
    architecture: Literal["amd64", "all"]
    filename: str = Field(pattern=r"^[A-Za-z0-9_+.%:~\-]+\.deb$")
    size_bytes: int = Field(gt=0, le=1024**3, strict=True)
    sha256: SHA256


class DevTestReleaseFreshnessException(Contract):
    """A proposed historical snapshot exception, never a grant or Managed policy."""

    mode: Literal["DEV_TEST"] = "DEV_TEST"
    purpose: Literal["ROS_BRIDGE_METADATA_REVIEW"] = "ROS_BRIDGE_METADATA_REVIEW"
    session_id: UUID
    run_id: UUID
    output_root: str
    release_sha256: SHA256
    release_date: AwareDatetime
    keyring_sha256: SHA256
    signing_fingerprint: str = Field(pattern=r"^[0-9A-F]{40}$")
    valid_from: AwareDatetime
    expires_at: AwareDatetime
    maximum_packages_requests: Literal[1] = 1
    risk: Literal["PINNED_HISTORICAL_RELEASE_NOT_PROVEN_CURRENT"] = (
        "PINNED_HISTORICAL_RELEASE_NOT_PROVEN_CURRENT"
    )
    execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def bounded(self):
        from pathlib import PurePosixPath

        path = PurePosixPath(self.output_root)
        if (
            not path.is_absolute()
            or ".." in path.parts
            or str(path) != self.output_root
            or "artifacts" not in path.parts
        ):
            raise ValueError("RELEASE_EXCEPTION_PRIVATE_ARTIFACT_ROOT_REQUIRED")
        if not 0 < (self.expires_at - self.valid_from).total_seconds() <= 86400:
            raise ValueError("RELEASE_EXCEPTION_WINDOW_INVALID")
        return self


class LocalAPTRepository(Contract):
    packages: tuple[DebianPackageLock, ...] = Field(min_length=1, max_length=2048)
    packages_sha256: SHA256
    release_sha256: SHA256
    inrelease_sha256: SHA256
    keyring_sha256: SHA256
    signing_fingerprint: str = Field(pattern=r"^[0-9A-F]{40}$")
    execution_authority: Literal[False] = False
    installed: Literal[False] = False

    @model_validator(mode="after")
    def unique_packages(self) -> Self:
        for values in (
            [row.package for row in self.packages],
            [row.filename for row in self.packages],
        ):
            if len(values) != len(set(values)):
                raise ValueError("APT_REPOSITORY_DUPLICATE_PACKAGE_OR_FILE")
        return self


class ROSPackagesSession(Contract):
    """One historical ROS index request; no DEB/install/runtime authority."""

    operation: Literal["PINNED_ROS_PACKAGES_METADATA_ONLY"] = "PINNED_ROS_PACKAGES_METADATA_ONLY"
    policy: DevTestReleaseFreshnessException
    inrelease_path: str
    keyring_path: str
    index_relative: Literal["main/binary-amd64/Packages.gz"] = "main/binary-amd64/Packages.gz"
    index_sha256: SHA256
    index_size_bytes: int = Field(gt=0, le=16 * 1024**2, strict=True)
    maximum_decoded_bytes: int = Field(default=64 * 1024**2, gt=0, le=64 * 1024**2, strict=True)
    maximum_seconds: Literal[300] = 300
    request_timeout_seconds: Literal[60] = 60
    critical_audit_seconds: Literal[5] = 5
    finalizer_seconds: Literal[30] = 30
    maximum_requests: Literal[1] = 1
    maximum_retries: Literal[0] = 0
    maximum_redirects: Literal[0] = 0
    implementation_sha256: SHA256
    curl_sha256: SHA256
    bound_files: dict[str, SHA256] = Field(min_length=1)
    execution_authority: Literal[False] = False

    @property
    def url(self) -> str:
        return "http://packages.ros.org/ros2/ubuntu/dists/noble/" + self.index_relative


class DebianInstalledSnapshot(Contract):
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    source: Literal["IMAGE_DPKG_STATUS", "IMAGE_PARTIAL_QUERY", "HISTORICAL_BUILD_STATUS"]
    source_sha256: SHA256
    architecture: Literal["amd64"] = "amd64"
    complete: bool = False
    rows: tuple[dict[str, str], ...] = ()
    explicitly_absent: tuple[str, ...] = ()

    @model_validator(mode="after")
    def coverage(self) -> Self:
        if self.complete and self.source != "IMAGE_DPKG_STATUS":
            raise ValueError("COMPLETE_IMAGE_STATUS_EVIDENCE_REQUIRED")
        names = [(r.get("Package"), r.get("Architecture")) for r in self.rows]
        if len(names) != len(set(names)) or any(n[0] in self.explicitly_absent for n in names):
            raise ValueError("INSTALLED_SNAPSHOT_AMBIGUOUS")
        for row in self.rows:
            if not all(row.get(k) for k in ("Package", "Version", "Architecture", "Status")):
                raise ValueError("INSTALLED_SNAPSHOT_FIELDS_REQUIRED")
        return self


class DebianRepositorySnapshot(Contract):
    origin: Literal["ROS", "UBUNTU"]
    source_uri: str
    index_sha256: SHA256
    authenticated: bool
    rows: tuple[dict[str, str], ...]
    freshness: Literal["PINNED_HISTORICAL", "NOT_VERIFIED"] = "NOT_VERIFIED"

    @model_validator(mode="after")
    def official_origin(self) -> Self:
        hosts = (
            ("packages.ros.org/ros2/ubuntu",)
            if self.origin == "ROS"
            else ("archive.ubuntu.com/ubuntu", "security.ubuntu.com/ubuntu")
        )
        if self.authenticated and self.source_uri not in {
            scheme + host for scheme in ("http://", "https://") for host in hosts
        }:
            raise ValueError("AUTHENTICATED_OFFICIAL_REPOSITORY_ORIGIN_REQUIRED")
        return self
