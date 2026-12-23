"""Cleanup owns signals and reaping; watching a zombie leader does not terminate it."""

import os
import signal
import subprocess
from types import SimpleNamespace

import pytest
from tests.unit.test_watchdog_exit_race import sampled as sampled_fixture

from adaptive_agent_harness.advisor import personal_worker as runner

sampled = sampled_fixture


@pytest.fixture
def cleanup_case(sampled, monkeypatch):
    guard, _, nodes, _ = sampled
    calls = []
    clock = [0.0]
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(runner.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))
    monkeypatch.setattr(runner.os, "pidfd_open", lambda _: os.open(os.devnull, os.O_RDONLY))
    monkeypatch.setattr(
        guard, "exited_identity", lambda pid, _: pid not in nodes or nodes[pid]["zombie"]
    )
    process = SimpleNamespace(pid=101, returncode=None)
    process.poll = lambda: process.returncode

    def wait(timeout):
        calls.append(("wait", timeout))
        if process.returncode is None:
            raise subprocess.TimeoutExpired("fixture", timeout)
        nodes.pop(101, None)
        return process.returncode

    def send(fd, sig):
        calls.append(("signal", sig))
        process.returncode = -sig
        nodes[101]["zombie"] = True

    process.wait = wait
    monkeypatch.setattr(runner.signal, "pidfd_send_signal", send)
    return guard, process, nodes, calls, clock


def test_completed_worker_is_waited_without_signals(cleanup_case):
    guard, process, _, calls, _ = cleanup_case
    process.returncode = 0
    assert runner.cleanup_personal_process(process, guard, 5)
    assert guard.owned_child_reaped and calls == [("wait", 5)]
    assert guard.data["cleanup"]["status"] == "COMPLETED"
    assert runner.cleanup_personal_process(process, guard, 5)
    assert not any(c[0] == "signal" for c in calls)


def test_sigterm_exit_does_not_escalate(cleanup_case):
    guard, process, _, calls, _ = cleanup_case
    assert runner.cleanup_personal_process(process, guard, 5)
    assert [c for c in calls if c[0] == "signal"] == [("signal", signal.SIGTERM)]
    assert process.returncode == -signal.SIGTERM


def test_sigterm_ignored_escalates_within_same_budget(cleanup_case, monkeypatch):
    guard, process, nodes, calls, clock = cleanup_case

    def send(fd, sig):
        calls.append(("signal", sig))
        if sig == signal.SIGKILL:
            process.returncode = -9
            nodes[101]["zombie"] = True

    monkeypatch.setattr(runner.signal, "pidfd_send_signal", send)
    assert runner.cleanup_personal_process(process, guard, 5)
    assert [c[1] for c in calls if c[0] == "signal"] == [signal.SIGTERM, signal.SIGKILL]
    assert 1 <= clock[0] < 5 and guard.data["cleanup"]["owned_child_reaped"]


@pytest.mark.parametrize("fault", ["pid", "wait", "deadline", "residue"])
def test_cleanup_failures_never_claim_success(cleanup_case, monkeypatch, fault):
    guard, process, nodes, calls, _ = cleanup_case
    if fault == "pid":
        process.pid = 102
    if fault == "wait":
        process.returncode = 0

        def broken(timeout):
            calls.append(("wait", timeout))
            raise ChildProcessError

        process.wait = broken
    if fault == "residue":
        nodes[102] = {"start": 9, "parent": 101, "group": 101, "zombie": True}
    assert not runner.cleanup_personal_process(process, guard, 0 if fault == "deadline" else 5)
    assert guard.data["cleanup"]["status"] == "FAILED"
    if fault in ("pid", "deadline"):
        assert not calls
    if fault == "wait":
        assert len([c for c in calls if c[0] == "wait"]) == 1


def test_signal_fd_identity_is_rechecked(cleanup_case, monkeypatch):
    from adaptive_agent_harness.advisor import personal_watchdog

    guard, _, nodes, calls, _ = cleanup_case

    def open_reused(_):
        nodes[101]["start"] = 8
        return os.open(os.devnull, os.O_RDONLY)

    monkeypatch.setattr(runner.os, "pidfd_open", open_reused)
    with pytest.raises(ValueError, match="IDENTITY_CHANGED"):
        runner.signal_personal_members(guard, signal.SIGTERM)
    assert not calls
    assert personal_watchdog.process_table()[101]["start"] == 8


def test_passive_watchdog_cleanup_never_sends_signals(sampled, monkeypatch):
    guard, _, _, _ = sampled
    monkeypatch.setattr(guard, "kill", lambda: pytest.fail("watchdog must not terminate"))
    assert not guard.cleanup(deadline=0)


def test_failed_cleanup_is_terminal_and_not_retried(cleanup_case):
    guard, process, _, calls, _ = cleanup_case
    assert not runner.cleanup_personal_process(process, guard, 0)
    before = list(calls)
    assert not runner.cleanup_personal_process(process, guard, 5)
    assert calls == before and guard.data["cleanup"]["status"] == "FAILED"


@pytest.mark.parametrize(
    "change", [{"status": "FAILED"}, {"owned_child_reaped": False}, {"remaining_descendants": 1}]
)
def test_cleanup_evidence_is_required_for_result_acceptance(change):
    executor = runner.PersonalLayaChoiceExecutor.__new__(runner.PersonalLayaChoiceExecutor)
    executor._approved_ram_bytes = 3 * 1024**3
    report = {
        "personal_runtime_verified": True,
        "sandbox_verified": False,
        "local_memory_observation": {
            "kernel_enforced": False,
            "monitoring_verified": True,
            "runner_state": "COMPLETED",
            "limit_bytes": 3 * 1024**3,
            "cleanup": {
                "status": "COMPLETED",
                "owned_child_reaped": True,
                "remaining_descendants": 0,
                **change,
            },
        },
    }
    assert not executor.verified_report(report)
