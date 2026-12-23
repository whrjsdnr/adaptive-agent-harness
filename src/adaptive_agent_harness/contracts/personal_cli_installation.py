"""User-owned venv installation, distinct from managed security or Agent authority."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from .base import SHA256, Contract
from .harness import HostPath


class PersonalWheelInput(Contract):
    path: HostPath
    sha256: SHA256
    size_bytes: int = Field(gt=0, le=64 * 1024**2)


class PersonalInstallRequest(Contract):
    operation: Literal["PERSONAL_CLI_INSTALL"] = "PERSONAL_CLI_INSTALL"
    wheels: tuple[PersonalWheelInput, ...] = Field(min_length=7, max_length=7)
    python_version: Literal["3.12.14"] = "3.12.14"
    interpreter: HostPath
    interpreter_sha256: SHA256
    installer: HostPath
    installer_sha256: SHA256
    target: HostPath
    requirements_path: HostPath


class PersonalInstallPlan(Contract):
    request: PersonalInstallRequest
    implementation_sha256: SHA256
    manifest_sha256: SHA256
    dependency_graph: dict[str, tuple[str, ...]]
    requirements_lock: str
    commands: tuple[tuple[str, ...], ...]
    environment: dict[str, str] = Field(
        default_factory=lambda: {
            "UV_OFFLINE": "1",
            "UV_NO_CONFIG": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    inherit_environment: Literal[False] = False
    cli_checks: dict
    content_findings: tuple[str, ...] = ()
    entrypoint: Literal["adaptive_agent_harness.cli:main"] = "adaptive_agent_harness.cli:main"
    sandbox: Literal[False] = False
    network_isolated: Literal[False] = False
    user_namespace_required: Literal[False] = False
    dependency_offline: Literal[True] = True
    max_installs: Literal[1] = 1
    timeout_seconds: Literal[180] = 180
    agent_execution_authorized: Literal[False] = False
    managed_install_verified: Literal[False] = False


class PersonalInstallReview(Contract):
    review_id: UUID = Field(default_factory=uuid4)
    operation: Literal["PERSONAL_CLI_INSTALL"] = "PERSONAL_CLI_INSTALL"
    plan_sha256: SHA256
    expires_at: AwareDatetime
    decision: Literal["REQUESTED", "APPROVE", "REJECT"] = "REQUESTED"
    acknowledges_user_process_execution: bool = False
    acknowledges_no_security_sandbox: bool = False
    acknowledges_content_findings: bool = False
    runtime_authority: Literal[False] = False


class PersonalInstallVerification(Contract):
    mode: Literal["SIMULATED"] = "SIMULATED"
    cli_passed: bool
    installed_cli_verified: Literal[False] = False
    error_code: str | None = None


class PersonalInstallResult(Contract):
    operation: Literal["PERSONAL_CLI_INSTALL"] = "PERSONAL_CLI_INSTALL"
    plan_sha256: SHA256
    state: Literal["SIMULATED_SUCCESS", "SIMULATED_FAILED"]
    executed: Literal[False] = False
    verification: PersonalInstallVerification
    audit: tuple[str, ...]
    partial_environment_action: Literal["NO_REAL_ENVIRONMENT_CREATED"] = (
        "NO_REAL_ENVIRONMENT_CREATED"
    )
    agent_execution_authorized: Literal[False] = False


class PersonalInstallExecutionReceipt(Contract):
    operation: Literal["PERSONAL_CLI_INSTALL"] = "PERSONAL_CLI_INSTALL"
    approval_sha256: SHA256
    plan_sha256: SHA256
    mode: Literal["SIMULATED", "USER_PROCESS"]
    state: Literal["FAILED", "SIMULATED_SUCCESS", "VERIFIED"]
    executed: bool
    installed_cli_verified: bool
    agent_execution_authorized: Literal[False] = False
    managed_install_verified: Literal[False] = False
    sandbox: Literal[False] = False
    commands: list[dict]
    audit: list[str]
    target: HostPath
    cleanup: Literal[
        "OWNED_PARTIAL_TARGET_PRESERVED_NO_AUTOMATIC_DELETE", "VERIFIED_ENVIRONMENT_RETAINED"
    ]
    error_code: str | None = None
    inventory_sha256: SHA256 | None = None
    failure_evidence: dict[str, str] | None = None

    @model_validator(mode="after")
    def evidence_level(self):
        if self.mode == "SIMULATED" and (
            self.executed or self.installed_cli_verified or self.state == "VERIFIED"
        ):
            raise ValueError("SIMULATION_IS_NOT_INSTALLATION")
        if self.installed_cli_verified and (not self.executed or self.state != "VERIFIED"):
            raise ValueError("INSTALLATION_EVIDENCE_REQUIRED")
        return self
