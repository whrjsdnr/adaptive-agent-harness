"""Review-only trusted product installation scope; never a Runtime exception."""

from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .harness import HostPath


class PersonalInstallationPolicy(Contract):
    operation: Literal["TRUSTED_PERSONAL_CLI_INSTALLATION_REVIEW"] = (
        "TRUSTED_PERSONAL_CLI_INSTALLATION_REVIEW"
    )
    wheels: dict[str, SHA256]
    python_version: Literal["3.12.14"] = "3.12.14"
    runtime_sha256: SHA256
    runtime_manifest_sha256: SHA256
    libraries_manifest_sha256: SHA256
    installer_sha256: SHA256
    implementation_sha256: SHA256
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    environment_sha256: SHA256
    output_root: HostPath
    cli_checks_sha256: SHA256
    namespace: Literal["DISTINCT_REQUIRED", "SHARED_RISK_REVIEW_ONLY"] = "DISTINCT_REQUIRED"
    risk_approval_id: UUID | None = None
    risk_approval_sha256: SHA256 | None = None
    risk_approval_expires_at: AwareDatetime | None = None
    cpu: Literal[1] = 1
    ram_bytes: Literal[536870912] = 536870912
    pids: Literal[16] = 16
    timeout_seconds: Literal[180] = 180
    uid: Literal[10001] = 10001
    network: Literal["none"] = "none"
    readonly_inputs: Literal[True] = True
    readonly_root: Literal[True] = True
    cap_drop: Literal["ALL"] = "ALL"
    no_new_privileges: Literal[True] = True
    home_mounted: Literal[False] = False
    max_installations: Literal[1] = 1
    agent_execution_authorized: Literal[False] = False
    execution_authorized: Literal[False] = False

    @model_validator(mode="after")
    def review_boundaries(self):
        path = PurePosixPath(self.output_root)
        if ".." in path.parts or str(path) != self.output_root or path == PurePosixPath("/"):
            raise ValueError("PERSONAL_INSTALL_OUTPUT_INVALID")
        refs = (self.risk_approval_id, self.risk_approval_sha256, self.risk_approval_expires_at)
        if any(x is not None for x in refs) and not all(x is not None for x in refs):
            raise ValueError("RISK_REFERENCE_INCOMPLETE")
        if self.risk_approval_expires_at and self.risk_approval_expires_at <= datetime.now(UTC):
            raise ValueError("RISK_REFERENCE_EXPIRED")
        return self
