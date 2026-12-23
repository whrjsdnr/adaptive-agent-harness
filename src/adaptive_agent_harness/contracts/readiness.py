"""Readiness evidence is advisory and never an execution grant."""

from typing import Literal

from pydantic import Field

from adaptive_agent_harness.contracts.base import SHA256, Contract

CapabilityStatus = Literal["SUPPORTED", "UNSUPPORTED", "UNKNOWN", "NOT_TESTED"]


class RuntimeCapability(Contract):
    backend: Literal["DOCKER", "NATIVE"] = "DOCKER"
    daemon_version: str | None = None
    security_options: tuple[str, ...] = ()
    cgroup_version: str | None = None
    remapping_configured: CapabilityStatus = "UNKNOWN"
    rootless_configured: CapabilityStatus = "UNKNOWN"
    separate_user_namespace: Literal["UNKNOWN", "NOT_TESTED"] = "NOT_TESTED"
    evidence_kind: Literal["STATIC", "DAEMON_QUERY"] = "STATIC"
    execution_authority: Literal[False] = False


class ReadinessCheck(Contract):
    name: str
    status: Literal["PASS", "BLOCKED", "UNKNOWN"]
    code: str
    action: str


class PersonalPreflight(Contract):
    # No READY/APPROVED: live Runtime checks remain authoritative.
    status: Literal["BLOCKED", "STATIC_CHECKS_PASSED"] = "BLOCKED"
    checks: tuple[ReadinessCheck, ...]
    fingerprints: dict[str, SHA256] = Field(default_factory=dict)
    execution_authority: Literal[False] = False
