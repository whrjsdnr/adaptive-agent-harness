"""Deployment preferences never grant runtime authority."""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field

from .base import SHA256, Contract, content_hash
from .harness import ContainerHarnessRequest
from .integration import PlatformConfiguration
from .profiles import OperationalRequirements


class OperatingProfile(Contract):
    profile_id: UUID = Field(default_factory=uuid4)
    mode: Literal["PERSONAL", "SERVER"]
    core: PlatformConfiguration
    backend: Literal["DOCKER", "NATIVE"] = "DOCKER"
    management_transport: Literal["LOCAL_UID"] = "LOCAL_UID"
    reporting: Literal["OPTIONAL_LOCAL", "CENTRAL_LOCAL"] = "OPTIONAL_LOCAL"
    recovery: Literal["EXPLICIT_RECONCILIATION"] = "EXPLICIT_RECONCILIATION"
    authentication: Literal["OS_USER_ONLY_NO_REMOTE_AUTH"] = "OS_USER_ONLY_NO_REMOTE_AUTH"

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))


class AgentPreparation(Contract):
    request: ContainerHarnessRequest
    requirements: OperationalRequirements = Field(default_factory=OperationalRequirements)


class PortableHarnessManifest(Contract):
    """No host paths/identity/credentials or transferable execution approval."""

    source_sha256: SHA256
    specification_sha256: SHA256
    dependency_manifest_sha256: SHA256
    dependency_lock_status: Literal["UNKNOWN"] = "UNKNOWN"
    python_requirement: str | None = None
    os_requirement: str | None = None
    architecture_requirement: str | None = None
    resource_cpu: float
    resource_ram_bytes: int
    separate_user_namespace: bool = True
    connection_plan_sha256: SHA256
    model_artifacts: Literal["REVALIDATE_ON_DESTINATION"] = "REVALIDATE_ON_DESTINATION"
    data_tool_bindings: Literal["REBIND_ON_DESTINATION"] = "REBIND_ON_DESTINATION"
    verification: Literal["STATIC_VERIFIED"] = "STATIC_VERIFIED"
    execution_authority: Literal[False] = False

    @property
    def digest(self) -> str:
        return content_hash(self.model_dump(mode="json"))
