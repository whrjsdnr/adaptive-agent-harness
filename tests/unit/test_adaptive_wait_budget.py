"""Synthetic clocks and recorded-path replay, never actual Agent placement."""

from collections import deque

import pytest
from tests.unit.test_harness_campaign import setup_campaign as setup_campaign
from tests.unit.test_io_adaptation import context as context
from tests.unit.test_io_adaptation import sample
from tests.unit.test_wheel_resource_control import Clock
from tests.unit.test_wheel_resource_control import sample as original_sample

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.io_adaptation import IOBinding, IOStrategy
from adaptive_agent_harness.contracts.wheel_resources import PayloadResourcePolicy
from adaptive_agent_harness.optimizer.evaluator import ExperimentEvaluator
from adaptive_agent_harness.optimizer.planner import CandidatePlanner
from adaptive_agent_harness.orchestration.adaptation_campaign import (
    HarnessAdaptationCampaign,
    io_runtime_binding,
)
from adaptive_agent_harness.runtime.resource_reassessment import replay_materialization_wait
from adaptive_agent_harness.runtime.wheel_resources import PayloadResourceControl


def resource_sample(full=0):
    return {**original_sample(full), "host_memory_PSI_total_us": {"some": 0, "full": 0}}


def policy(budget):
    strategy = IOStrategy(pause_budget_seconds=budget)
    return PayloadResourcePolicy(
        memory_profile="INERT_DEV_TEST_C20",
        hard_full_percent=20,
        pause_full_percent=10,
        sustained_full_pressure_seconds=15,
        maximum_readiness_wait_seconds=60,
        cooperative_io=True,
        maximum_stream_bytes_per_second=strategy.stream_bytes_per_second,
        independent_io_observation=True,
        maximum_total_pause_seconds=budget,
        io_strategy=strategy,
        io_binding=IOBinding(
            storage_sha256="a" * 64,
            hardware_sha256="b" * 64,
            candidate_sha256="c" * 64,
            strategy_sha256=content_hash(strategy.model_dump()),
        ),
    )


def test_budget_is_opt_in_exact_bound_and_preserves_legacy_hash_fields():
    assert PayloadResourcePolicy().maximum_total_pause_seconds == 120
    assert "pause_budget_seconds" not in IOStrategy().model_dump()
    for budget in [119, 901, True, "450"]:
        with pytest.raises(ValueError):
            IOStrategy(pause_budget_seconds=budget)
    with pytest.raises(ValueError, match="WAIT_BUDGET_EXACT"):
        PayloadResourcePolicy(maximum_total_pause_seconds=450)
    data = policy(450).model_dump()
    data["maximum_total_pause_seconds"] = 480
    with pytest.raises(ValueError, match="WAIT_BUDGET_EXACT"):
        PayloadResourcePolicy.model_validate(data)
    assert policy(450).maximum_pause_seconds == 60


@pytest.mark.parametrize("budget,halts", [(120, True), (450, False)])
def test_actual_control_repeated_short_warnings_keeps_checkpoint_audit_and_deadline(budget, halts):
    clock = Clock()
    inputs = deque([resource_sample()])
    gate = PayloadResourceControl(
        policy(budget),
        sample=lambda: inputs.popleft() if len(inputs) > 1 else inputs[0],
        hard_check=clock.hard,
        deadline=1800,
        clock=clock,
        sleep=clock.sleep,
    )
    gate.preflight()
    events = []
    for _ in range(40):
        inputs.clear()
        inputs.extend([resource_sample(6), resource_sample()])
        clock.sleep(0.5)
        try:
            gate.before_file(
                checkpoint=lambda: events.append("CHECKPOINT"),
                commit=lambda kind, _: events.append(kind),
            )
        except TimeoutError as error:
            assert halts and "PAUSE_BUDGET" in str(error)
            break
    assert (gate.state == "HALTED") == halts
    assert gate.deadline == 1800 and events[:3] == [
        "CHECKPOINT",
        "PAYLOAD_PAUSED",
        "PAYLOAD_RESUMED",
    ]
    if not halts:
        assert gate.total_pause > 120 and gate.files_started == 40


@pytest.mark.parametrize(
    "fault", ["continuous", "oom", "observer", "audit", "checkpoint", "deadline"]
)
def test_extended_budget_cannot_mask_actual_hard_failures(fault):
    clock = Clock()
    row = resource_sample()
    gate = PayloadResourceControl(
        policy(450),
        sample=lambda: row,
        hard_check=clock.hard,
        deadline=1800,
        clock=clock,
        sleep=clock.sleep,
    )
    gate.preflight()
    row["host"]["memory_full_avg10"] = 6
    if fault == "oom":
        row["host"]["oom_kill_count"] = 1
    if fault == "deadline":
        gate.deadline = clock.now + 1

    def fail(*_):
        raise ValueError("INJECTED_" + fault)

    if fault == "observer":
        gate.hard_check = fail
    clock.sleep(0.5)
    with pytest.raises((ValueError, TimeoutError)):
        gate.before_file(
            checkpoint=fail if fault == "checkpoint" else lambda: None,
            commit=fail if fault == "audit" else lambda *_: None,
        )
    assert gate.state == "HALTED" and clock.now <= 71


def trace_context(data):
    rows = tuple(sample(i * 0.5, phase="PAUSED" if i % 30 < 12 else "RUNNING") for i in range(700))
    return data.model_copy(
        update={
            "samples": rows,
            "materialization_trace": True,
            "payload_bytes": 1248614493,
            "payload_files": 16819,
        }
    )


def test_recorded_replay_120_exhaustion_and_censored_extended_budget(context):
    _, data, _ = context
    data = trace_context(data)
    assert (
        replay_materialization_wait(data, IOStrategy())["reason"] == "PAYLOAD_RESOURCE_PAUSE_BUDGET"
    )
    replay = replay_materialization_wait(data, IOStrategy(pause_budget_seconds=450))
    assert replay["state"] == "CENSORED_PREFIX_ONLY" and not replay["full_payload_verified"]
    assert replay["throughput_improvement"] is None


@pytest.mark.parametrize(
    "fault,value",
    [
        ("oom", 1),
        ("observer_alive", False),
        ("supervisor_alive", False),
        ("audit_ok", False),
        ("checkpoint_ok", False),
        ("deadline_expired", True),
        ("approval_expired", True),
        ("memory_full", 21),
    ],
)
def test_replay_protection_precedes_candidate_preference(context, fault, value):
    _, data, _ = context
    data = trace_context(data)
    rows = list(data.samples)
    rows[10] = rows[10].model_copy(update={fault: value})
    data = data.model_copy(update={"samples": tuple(rows)})
    assert (
        replay_materialization_wait(data, IOStrategy(pause_budget_seconds=900))["state"] == "HALTED"
    )


def test_planner_evaluator_select_and_restore_without_rerunning(context, monkeypatch):
    baseline, data, root = context
    data = trace_context(data)
    manager = HarnessAdaptationCampaign(root / "wait.sqlite", "wait-fixture")
    cycle = manager.evaluate_io("wait", baseline, data)
    assert len(cycle.candidates) >= 10
    proposal = {
        "protocol": "IO_ADAPTATION_PROPOSAL_V1",
        "input": data.model_dump(mode="json"),
        "cycle": cycle.model_dump(mode="json"),
        "execution_authority": False,
    }
    bound = io_runtime_binding(proposal)
    assert bound["strategy"]["pause_budget_seconds"] > 120
    assert not cycle.optimization_verified
    monkeypatch.setattr(
        CandidatePlanner, "propose_io_adaptation", lambda *a, **k: pytest.fail("REPLAY")
    )
    assert (
        HarnessAdaptationCampaign(root / "wait.sqlite", "wait-fixture").evaluate_io(
            "wait", baseline, data
        )
        == cycle
    )


def test_wait_candidate_never_resets_extended_parent_to_old_value_by_omission(context):
    baseline, data, _ = context
    baseline = baseline.model_copy(
        update={"controls": {**baseline.controls, "io_pause_budget_seconds": 450}}
    )
    data = trace_context(data)
    candidates = CandidatePlanner().propose_io_adaptation(baseline, data.profile, wait_context=data)
    assert any(IOStrategy.from_controls(c.controls).pause_budget_seconds == 120 for c in candidates)
    rows = [ExperimentEvaluator().evaluate_io_candidate(c, data) for c in candidates]
    assert any(r.gates["recorded_pause_prefix_safe"] is False for r in rows)
