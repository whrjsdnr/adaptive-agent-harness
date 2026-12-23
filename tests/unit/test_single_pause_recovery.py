"""Independent terminal timing and synthetic clocks; never real payload execution."""

import os

import pytest
from tests.unit.test_adaptive_wait_budget import policy, resource_sample
from tests.unit.test_harness_campaign import setup_campaign as setup_campaign
from tests.unit.test_io_adaptation import context as context
from tests.unit.test_io_adaptation import sample
from tests.unit.test_payload_io_observation import setup_control
from tests.unit.test_wheel_resource_control import Clock

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.io_adaptation import IOAdaptationInput, IOStrategy
from adaptive_agent_harness.contracts.wheel_resources import PayloadResourcePolicy
from adaptive_agent_harness.orchestration.adaptation_campaign import (
    HarnessAdaptationCampaign,
    io_runtime_binding,
)
from adaptive_agent_harness.porting.rootfs_io import PayloadIOWatch
from adaptive_agent_harness.runtime.resource_reassessment import replay_materialization_wait
from adaptive_agent_harness.runtime.wheel_resources import PayloadResourceControl


def bound_policy(single=90):
    data = policy(390).model_dump()
    strategy = IOStrategy(pause_budget_seconds=390, single_pause_seconds=single)
    data["io_strategy"] = strategy.model_dump()
    data["io_binding"]["strategy_sha256"] = content_hash(strategy.model_dump())
    data["maximum_pause_seconds"] = single
    return PayloadResourcePolicy.model_validate(data)


def terminal_context(data):
    return IOAdaptationInput.model_validate(
        {
            **data.model_dump(),
            "samples": [sample(i * 0.5, 3.08, phase="PAUSED").model_dump() for i in range(120)],
            "materialization_trace": True,
            "terminal_pause_seconds": 60.0015,
            "payload_bytes": 1024**2,
        }
    )


def test_terminal_observer_event_cannot_disappear_between_worker_samples(context):
    _, data, _ = context
    data = terminal_context(data)
    # Last Worker sample at 59.5 seconds; independently recorded failure at 60.0015.
    assert (
        replay_materialization_wait(data, IOStrategy(pause_budget_seconds=390))["reason"]
        == "PAYLOAD_RESOURCE_PAUSE_BUDGET"
    )
    replay = replay_materialization_wait(
        data, IOStrategy(pause_budget_seconds=390, single_pause_seconds=90)
    )
    assert replay["state"] == "CENSORED_PREFIX_ONLY"
    assert replay["final_pressure_unresolved"] and not replay["full_payload_verified"]
    assert replay["throughput_improvement"] is None


def test_opt_in_binding_defaults_and_forbidden_unbound_extension():
    assert "single_pause_seconds" not in IOStrategy().model_dump()
    assert PayloadResourcePolicy().maximum_pause_seconds == 60
    with pytest.raises(ValueError, match="SINGLE_PAUSE_EXACT"):
        PayloadResourcePolicy(maximum_pause_seconds=90)
    data = bound_policy().model_dump()
    data["maximum_pause_seconds"] = 120
    with pytest.raises(ValueError, match="SINGLE_PAUSE_EXACT"):
        PayloadResourcePolicy.model_validate(data)
    assert bound_policy().resume_io_full_percent == 2
    assert bound_policy().healthy_seconds == 3
    for invalid in [59, 301, True, "90"]:
        with pytest.raises(ValueError):
            IOStrategy(single_pause_seconds=invalid)


@pytest.mark.parametrize(
    "fault",
    [
        "observer_alive",
        "supervisor_alive",
        "audit_ok",
        "checkpoint_ok",
        "oom",
        "memory_full",
        "deadline_expired",
        "approval_expired",
    ],
)
def test_longer_candidate_still_rejects_other_protection_failures(context, fault):
    _, data, _ = context
    data = terminal_context(data)
    rows = list(data.samples)
    value = (
        1
        if fault == "oom"
        else 21
        if fault == "memory_full"
        else True
        if fault.endswith("expired")
        else False
    )
    rows[10] = rows[10].model_copy(update={fault: value})
    replay = replay_materialization_wait(
        data.model_copy(update={"samples": tuple(rows)}),
        IOStrategy(pause_budget_seconds=390, single_pause_seconds=90),
    )
    assert replay["state"] == "HALTED"
    assert replay["reason"] != "PAYLOAD_RESOURCE_PAUSE_BUDGET"


@pytest.mark.parametrize("recover", [True, False])
def test_worker_exact_wait_extension_never_changes_recovery_threshold(recover):
    clock = Clock()
    gate = PayloadResourceControl(
        bound_policy(),
        sample=resource_sample,
        hard_check=clock.hard,
        deadline=1800,
        clock=clock,
        sleep=clock.sleep,
    )
    gate.preflight()
    start = clock.now

    def observation():
        row = resource_sample()
        row["io_full_avg10"] = (
            (11 if clock.now - start < 1 else 3.08) if not recover or clock.now - start < 70 else 0
        )
        return row

    gate.sample = observation
    clock.sleep(0.5)  # Expire the last healthy preflight sample before the warning.
    events = []
    if recover:
        gate.before_file(
            checkpoint=lambda: events.append("checkpoint"),
            commit=lambda kind, _: events.append(kind),
        )
        assert gate.state == "RUNNING" and 73 <= clock.now - start < 90
        assert "PAYLOAD_RESUMED" in events
    else:
        with pytest.raises(TimeoutError, match="PAUSE_BUDGET"):
            gate.before_file(checkpoint=lambda: None, commit=lambda *_: None)
        assert gate.state == "HALTED" and 90 <= clock.now - start < 91


def test_independent_observer_uses_same_exact_pause_cap(tmp_path):
    clock, _, io, path, *_ = setup_control(tmp_path)
    try:
        watch = PayloadIOWatch(path, "a" * 64, maximum_pause_seconds=90, clock=clock)
        io.emit({"kind": "STATE", "state": "PAUSING", "monotonic": clock()})
        watch.check(clock(), {"state": "S"})
        clock.sleep(60.5)
        watch.check(clock(), {"state": "S"})
        clock.sleep(30)
        with pytest.raises(TimeoutError, match="PAUSE_BUDGET"):
            watch.check(clock(), {"state": "S"})
    finally:
        os.close(io.fd)


def test_campaign_generates_comparisons_and_persists_review_only(context):
    baseline, data, root = context
    data = terminal_context(data)
    manager = HarnessAdaptationCampaign(root / "single.sqlite", "single-pause")
    cycle = manager.evaluate_io("recorded-terminal", baseline, data)
    assert len(cycle.candidates) > 20
    assert len({c.model_dump_json() for c in cycle.candidates}) == len(cycle.candidates)
    bound = io_runtime_binding(
        {
            "protocol": "IO_ADAPTATION_PROPOSAL_V1",
            "input": data.model_dump(mode="json"),
            "cycle": cycle.model_dump(mode="json"),
            "execution_authority": False,
        }
    )
    assert bound["strategy"]["single_pause_seconds"] == 90
    assert not bound["execution_authority"] and not cycle.optimization_verified
    for observation in cycle.observations:
        if observation.diagnostics["strategy"].get("single_pause_seconds", 60) == 60:
            assert observation.gates["recorded_pause_prefix_safe"] is False
    assert manager.load().cycles[0] == cycle


def test_terminal_timing_requires_a_censored_materialization_context(context):
    _, data, _ = context
    with pytest.raises(ValueError, match="TERMINAL_PAUSE"):
        IOAdaptationInput.model_validate({**data.model_dump(), "terminal_pause_seconds": 60})


def test_existing_tui_renders_optional_policy_diff_without_missing_default(monkeypatch):
    from adaptive_agent_harness.project_console import ProjectConsole

    ui = ProjectConsole(ask=lambda _: "7", write=lambda _: None)
    shown = []
    baseline = IOStrategy().controls()
    strategy = IOStrategy(pause_budget_seconds=390, single_pause_seconds=90)
    monkeypatch.setattr(
        ui,
        "linked_evidence",
        lambda: {
            "io_adaptation": {
                "storage": {
                    "identity": {
                        "filesystem": "ext4",
                        "block_device": "fixture",
                        "windows_mount": False,
                    }
                },
                "baseline": {"controls": baseline},
                "decision": {"review_candidate_sha256": "a" * 64, "historical_readiness": False},
                "candidate_count": 1,
                "approval": "NEW_EXACT_REVIEW_REQUIRED",
                "storage_fingerprint": "b" * 64,
                "candidates": [
                    {"id": "a" * 64, "settings": strategy.model_dump(), "gates": {"bound": True}}
                ],
            }
        },
    )
    monkeypatch.setattr(ui, "show", shown.append)
    ui.menu(4)
    assert "single_pause_seconds=90" in shown[0]["candidates"][0]
    assert "pause_budget_seconds=390" in shown[0]["candidates"][0]
    assert shown[0]["runtime_ready"] is False
