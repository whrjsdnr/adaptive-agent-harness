"""Tiny inert fixtures: mid-file isolation, exact hashes and byte pacing, never inference."""

import stat

import pytest
from tests.unit.test_wheel_resource_control import Clock, sample
from tests.unit.test_wheel_runtime_materialization import bundle as bundle

from adaptive_agent_harness.contracts.wheel_resources import PayloadResourcePolicy
from adaptive_agent_harness.porting.vision_packaging import (
    materialize_wheel_runtime_payload,
    verify_wheel_runtime_payload,
)
from adaptive_agent_harness.porting.wheel_checkpoint import (
    WheelPayloadRecovery,
    verify_payload_checkpoints,
)
from adaptive_agent_harness.runtime.wheel_resources import PayloadResourceControl


def policy(stream_rate=8388608):
    return PayloadResourcePolicy(
        memory_profile="INERT_DEV_TEST_C20",
        hard_full_percent=20,
        pause_full_percent=10,
        sustained_full_pressure_seconds=15,
        maximum_readiness_wait_seconds=60,
        cooperative_io=True,
        maximum_stream_bytes_per_second=stream_rate,
    )


def controller(clock, full=lambda: 0, *, stream_rate=8388608):
    def read():
        row = sample(full())
        row["host_memory_PSI_total_us"] = {"full": 0, "some": 0}
        return row

    g = PayloadResourceControl(
        policy(stream_rate),
        sample=read,
        hard_check=clock.hard,
        deadline=1800,
        clock=clock,
        sleep=clock.sleep,
    )
    g.preflight()
    return g


def test_byte_pacing_has_bound_and_keeps_hard_checks_alive():
    clock = Clock()
    g = controller(clock)
    start = clock.now
    before = len(clock.hard_checks)
    for _ in range(8):
        g.observe("MEMBER_READ_WRITE_HASH", 1024**2)
    assert clock.now - start >= 1 and g.stream_paced_bytes == 8 * 1024**2
    assert len(clock.hard_checks) > before + 8 and g.deadline == 1800
    assert not g.policy.extends_session_budget


def test_lower_reviewed_rate_changes_pacing_without_relaxing_any_protection():
    durations = []
    for rate in (8388608, 4194304):
        clock = Clock()
        g = controller(clock, stream_rate=rate)
        started = clock.now
        for _ in range(8):
            g.observe("MEMBER_READ_WRITE_HASH", 1024**2)
        durations.append(clock.now - started)
        assert g.policy.hard_full_percent == 20 and g.policy.resume_io_full_percent == 2
        assert g.deadline == 1800 and len(clock.hard_checks) > 8
    assert durations[1] >= 2 * durations[0]


@pytest.mark.parametrize("rate", [1, 4194305, 16777216])
def test_unreviewed_stream_rates_remain_rejected(rate):
    with pytest.raises(ValueError):
        policy(rate)


def test_recent_stall_detects_rise_before_avg10_warning():
    clock = Clock()
    g = controller(clock)
    clock.sleep(0.5)
    row = sample(1)
    row["host_memory_PSI_total_us"] = {"full": 100000, "some": 100000}
    g.sample = lambda: row
    g.check()
    assert g.recent_full_stall_percent >= 5
    assert not g._healthy(g.last)  # Do not claim recovery while short-window stalls continue.


def test_short_chunk_guard_cost_cannot_produce_negative_sleep():
    clock = Clock()
    g = controller(clock)
    original = g.check

    def slow_check():
        clock.sleep(0.001)
        return original()

    g.check = slow_check
    g.observe("MEMBER_READ_WRITE_HASH", 16)
    assert g.stream_paced_bytes == 16 and g.state == "RUNNING"


@pytest.mark.parametrize("fault", ["missing_total", "counter_reset", "wrong_profile"])
def test_cooperative_policy_fails_closed(fault):
    if fault == "wrong_profile":
        with pytest.raises(ValueError):
            PayloadResourcePolicy(cooperative_io=True, maximum_stream_bytes_per_second=8388608)
        return
    clock = Clock()
    g = controller(clock)
    clock.sleep(0.5)
    row = sample()
    if fault == "counter_reset":
        row["host_memory_PSI_total_us"] = {"full": -1, "some": 0}
    g.sample = lambda: row
    with pytest.raises(ValueError):
        g.check()
    assert g.state == "HALTED"


@pytest.mark.parametrize("fail_checkpoint", [False, True])
def test_midfile_pause_never_publishes_incomplete_file(bundle, fail_checkpoint):
    output, plan, *_ = bundle
    clock = Clock()
    warn = [None]
    injected = [False]
    g = controller(clock, lambda: 7 if warn[0] is not None and clock.now < warn[0] else 0)
    recovery = WheelPayloadRecovery(output, plan, resource_policy=g.policy.model_dump())
    events = []
    recovery.file_gate = lambda: g.before_file(
        checkpoint=lambda: recovery.checkpoint(observe=lambda *_: g._hard()), commit=lambda *_: None
    )

    def chunk(pending, flush):
        def checkpoint():
            flush()
            temp = recovery.directory / pending["temporary_name"]
            assert temp.exists() and stat.S_IMODE(temp.stat().st_mode) == 0o600
            assert not (output / pending["path"]).exists()
            assert pending["published"] is False
            if fail_checkpoint:
                raise ValueError("SYNTHETIC_CHECKPOINT_FAILURE")
            recovery.checkpoint(observe=lambda *_: g._hard())
            proof = verify_payload_checkpoints(recovery.directory, plan)
            assert proof["durable_completed_files"] == 0

        g.safe_point(
            checkpoint=checkpoint,
            commit=lambda kind, data: events.append((kind, data)),
            pending=pending,
        )

    recovery.chunk_gate = chunk

    def observe(kind, amount):
        if kind == "MEMBER_READ_WRITE_HASH" and not injected[0]:
            injected[0] = True
            clock.sleep(0.5)
            warn[0] = clock.now + 0.5
        g.observe(kind, amount)

    if fail_checkpoint:
        with pytest.raises(ValueError, match="CHECKPOINT_FAILURE"):
            materialize_wheel_runtime_payload(
                output, plan, authorize=lambda _: True, observe=observe, recovery=recovery
            )
        assert not [p for p in output.rglob("*") if p.is_file()]
        assert list(recovery.directory.glob("pending-*"))
    else:
        result = materialize_wheel_runtime_payload(
            output, plan, authorize=lambda _: True, observe=observe, recovery=recovery
        )
        assert [e[0] for e in events] == ["PAYLOAD_PAUSED", "PAYLOAD_RESUMED"]
        assert events[0][1]["pending_private_file"]["published"] is False
        assert (
            verify_wheel_runtime_payload(output, plan, result, observe=lambda *_: None)[
                "files_verified"
            ]
            == 5
        )
        assert g.files_started == len(plan["members"])


def test_new_recovery_subject_requires_chunk_gate(bundle):
    output, plan, *_ = bundle
    r = WheelPayloadRecovery(output, plan, resource_policy=policy().model_dump())
    r.file_gate = lambda: None
    with pytest.raises(ValueError, match="COOPERATIVE_GATE_REQUIRED"):
        materialize_wheel_runtime_payload(
            output, plan, authorize=lambda _: True, observe=lambda *_: None, recovery=r
        )
