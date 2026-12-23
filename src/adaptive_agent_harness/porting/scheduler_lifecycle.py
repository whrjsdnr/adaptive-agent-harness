"""Review adapter over the existing Edge dispatcher, no new execution backend."""

from adaptive_agent_harness.porting.edge_validation_review import EdgeDispatchContext
from adaptive_agent_harness.runtime.scheduler_lifecycle import (
    STOP_CONTRACT,
    LifecycleAuthority,
    LifecycleSessionPolicy,
)


class LifecycleDispatchContext(EdgeDispatchContext):
    protocol = "PHASE17_R2_SCHEDULER_STOP_V1"
    counters = LifecycleAuthority.counters
    policy_type = LifecycleSessionPolicy
    authority_class = LifecycleAuthority

    def validate(self, path, expected, *, fresh=True):
        view = super().validate(path, expected, fresh=fresh)
        if view["scope"].get("stop_contract") != STOP_CONTRACT:
            raise ValueError("LIFECYCLE_STOP_CONTRACT_CHANGED")
        return view
