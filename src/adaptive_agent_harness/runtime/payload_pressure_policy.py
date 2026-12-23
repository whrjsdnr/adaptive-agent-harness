"""Explicit fifth-grant, inert-only memory policy; Managed/default guards stay intact."""

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import BridgeDirectABIWatchdogPolicy
from adaptive_agent_harness.contracts.wheel_resources import PayloadResourcePolicy
from adaptive_agent_harness.runtime.buildkit_observation import BuildPressureGuard


def memory_policy_contract(scope: dict) -> dict | None:
    raw = scope.get("resource_policy")
    if raw is None:
        return None
    p = PayloadResourcePolicy.model_validate(raw)
    if p.memory_profile == "LEGACY10":
        return None
    limits = scope["resources"]
    if (
        scope["protocol"] != "INERT_WHEEL_PAYLOAD_SESSION_V1"
        or scope["maximum_attempts"] != 1
        or scope["maximum_seconds"] != 1800
        or scope["network"] != "none"
        or scope["runtime_execution"] is not False
        or scope["downloads"] != 0
        or scope["installations"] != 0
        or limits["address_space_bytes"] != 3 * 1024**3
        or limits["real_uid_task_limit"] != 128
        or len(limits["cpu_affinity"]) != 2
    ):
        raise ValueError("PAYLOAD_MEMORY_POLICY_INERT_SCOPE_REQUIRED")
    BridgeDirectABIWatchdogPolicy.model_validate(scope["host_policy"])
    return {
        "protocol": "SCOPED_INERT_PAYLOAD_MEMORY_C20_V1",
        "resource_policy": p.model_dump(),
        "base_host_policy_sha256": content_hash(scope["host_policy"]),
        "environment_sha256": scope["environment_sha256"],
        "plan_sha256": scope["plan_sha256"],
        "session_id": scope["session_id"],
        "output": scope["output"],
        "uid_gid": scope["uid_gid"],
        "resources": limits,
        "maximum_seconds": 1800,
        "maximum_attempts": 1,
        "network": "none",
        "runtime_execution": False,
        "managed_policy_changed": False,
    }


def require_memory_policy_contract(scope: dict) -> dict | None:
    expected = memory_policy_contract(scope)
    if scope.get("memory_policy_contract") != expected:
        raise ValueError("PAYLOAD_MEMORY_POLICY_CONTRACT_CHANGED")
    return expected


class ScopedInertPressureGuard:
    """Only full PSI differs. Some PSI/RAM/Swap/OOM/CPU/disk still use the base guard."""

    def __init__(self, policy, contract):
        self.base = BuildPressureGuard(policy)
        self.contract = contract
        self.since = None

    def evaluate(self, sample, baseline, now):
        reason = self.base.evaluate(
            sample.model_copy(update={"memory_full_avg10": 0.0}), baseline, now
        )
        if reason:
            return reason
        if sample.memory_full_avg10 > 20:
            return "HOST_PAYLOAD_FULL_PSI_EMERGENCY"
        if sample.memory_full_avg10 > 10:
            self.since = now if self.since is None else self.since
            if now - self.since >= 15:
                return "HOST_PAYLOAD_FULL_PSI_SUSTAINED"
        else:
            self.since = None
        return None


def pressure_guard_for_scope(base_policy, scope):
    contract = require_memory_policy_contract(scope)
    if contract is None:
        return BuildPressureGuard(base_policy)
    if not isinstance(base_policy, BridgeDirectABIWatchdogPolicy):
        raise ValueError("PAYLOAD_MEMORY_POLICY_BASE_REQUIRED")
    return ScopedInertPressureGuard(base_policy, contract)
