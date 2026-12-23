"""Offline policy replay and bounded readiness; no new real-agent execution."""

import pytest
from tests.unit.test_wheel_resource_control import Clock, sample

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.resource_reassessment import policy_candidates
from adaptive_agent_harness.contracts.wheel_resources import PayloadResourcePolicy
from adaptive_agent_harness.runtime.resource_reassessment import replay_policy
from adaptive_agent_harness.runtime.wheel_resources import PayloadResourceControl


def trace(values):
    return [
        {"at": i * 0.5, "full": value, "oom": 0, "available_bytes": 5 * 1024**3}
        for i, value in enumerate(values)
    ]


def test_censored_realistic_spike_cannot_be_reported_as_success_or_known_wait():
    policies = policy_candidates("a" * 64)
    rows = trace([0, 5, 8, 12.08])
    a, b, c = (replay_policy(rows, policy) for policy in policies.values())
    assert a["reason"] == "FULL_PSI_HARD_CAP"
    for result in [b, c]:
        assert result["halt_count_within_observed_prefix"] == 0
        assert result["pause_entries"] == 1 and result["recording_ends_while_paused"]
        assert result["time_to_recovery_seconds"] is None
        assert result["continuation_success"] == "UNKNOWN" and not result["execution_authority"]


def test_sustained_pressure_and_recovery_remain_separate_hypotheses():
    policies = policy_candidates("b" * 64)
    continuous = trace([11] * 40)
    assert replay_policy(continuous, list(policies.values())[2])["reason"] == "SUSTAINED_PRESSURE"
    recovered = trace([11] * 6 + [0] * 8)
    result = replay_policy(recovered, list(policies.values())[2])
    assert result["resume_entries"] == 1 and result["state_at_recording_end"] == "RUNNING"
    assert result["continuation_success"] == "UNKNOWN"


@pytest.mark.parametrize("fault", ["oom", "audit", "supervisor", "expiry"])
def test_all_candidates_preserve_non_psi_protection(fault):
    for policy in policy_candidates("c" * 64).values():
        rows = trace([6, 6, 6])
        if fault == "oom":
            rows[1]["oom"] = 1
        elif fault == "audit":
            rows[1]["audit_ok"] = False
        elif fault == "supervisor":
            rows[1]["supervisor_alive"] = False
        else:
            rows[1]["deadline_expired"] = True
        result = replay_policy(rows, policy)
        assert result["halt_count_within_observed_prefix"] == 1
        assert result["reason"] == "NON_PSI_PROTECTION"


@pytest.mark.parametrize(
    "fixture", ["real_drone_requirements", "mog2_fixture", "light_python_fixture"]
)
def test_candidate_configuration_is_bound_to_environment_not_agent_name(fixture):
    env = content_hash({"fixture": fixture, "cpu": 2, "ram_bytes": 3 * 1024**3})
    plans = policy_candidates(
        env, hardware_profile_sha256=content_hash({"declared_test_budget": 3})
    )
    assert all(p.environment_sha256 == env and not p.execution_authority for p in plans.values())
    with pytest.raises(ValueError):
        PayloadResourcePolicy.model_validate(list(plans.values())[1].model_dump())


def test_readiness_waits_for_new_continuous_window_without_extending_budget():
    clock = Clock()
    gate = PayloadResourceControl(
        PayloadResourcePolicy(maximum_readiness_wait_seconds=60),
        sample=lambda: sample(2.68 if 9 <= clock.now < 12 else 0),
        hard_check=clock.hard,
        deadline=1800,
        clock=clock,
        sleep=clock.sleep,
    )
    result = gate.preflight()
    assert result["preflight_verified"] and clock.now == 22
    assert result["preflight_wait_samples"] > 0 and gate.deadline == 1800
    with pytest.raises(ValueError, match="NO_REACTIVATION"):
        gate.preflight()


@pytest.mark.parametrize(
    "kind", ["persistent", "hard_cap", "oom", "timeout", "supervisor", "cgroup_oom"]
)
def test_bounded_readiness_does_not_weaken_hard_protection(kind):
    clock = Clock()

    def read():
        row = sample(3 if kind == "persistent" else 11 if kind == "hard_cap" else 0)
        if kind == "oom" and clock.now >= 1:
            row["host"]["oom_kill_count"] = 1
        if kind == "cgroup_oom":
            row["cgroup_memory_events"] = {"oom_kill": int(clock.now >= 1)}
        return row

    def hard():
        if kind == "supervisor" and clock.now >= 1:
            raise ValueError("SUPERVISOR_LOST")

    gate = PayloadResourceControl(
        PayloadResourcePolicy(maximum_readiness_wait_seconds=60),
        sample=read,
        hard_check=hard,
        deadline=1 if kind == "timeout" else 1800,
        clock=clock,
        sleep=clock.sleep,
    )
    with pytest.raises((ValueError, TimeoutError)):
        gate.preflight()
    assert gate.state == "HALTED" and clock.now <= 60


def test_mild_pressure_does_not_prove_10_percent_cap_is_overconservative():
    rows = trace([0, 0.5, 1, 2.68])
    for policy in policy_candidates("d" * 64).values():
        result = replay_policy(rows, policy)
        assert result["halt_count_within_observed_prefix"] == 0 and result["pause_entries"] == 0
