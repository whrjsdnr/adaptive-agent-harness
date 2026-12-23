"""Positive kernel terminal evidence, not eventual exit0, controls missing-mm handling."""

from pathlib import Path

import pytest
from tests.unit.test_personal_runtime_ordering import running as running_fixture
from tests.unit.test_watchdog_exit_race import sampled as sampled_fixture

from adaptive_agent_harness.advisor import personal_proc, personal_watchdog
from adaptive_agent_harness.contracts.laya_worker import LocalMemoryObservation

sampled = sampled_fixture
running = running_fixture


@pytest.fixture
def terminal_tasks(monkeypatch):
    paths = [Path("/proc/101/task/101"), Path("/proc/101/task/102")]
    nodes = {101: ("R", 7, 4), 102: ("R", 8, 4)}
    status = {"Tgid": "101", "State": "R", "Threads": "2"}
    monkeypatch.setattr(personal_proc, "task_stat", lambda _: ("R", 7))
    monkeypatch.setattr(Path, "iterdir", lambda _: iter(paths))
    monkeypatch.setattr(personal_proc, "task_identity", lambda path: nodes[int(path.parent.name)])
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_k: "Tgid: 101\nState: R\nThreads: 2\n")
    return paths, nodes, status


def test_all_kernel_exiting_tids_are_pending_not_accepted(terminal_tasks):
    _, _, status = terminal_tasks
    snapshot = {}
    memory, event = personal_proc.group_memory(101, 7, status, snapshot)
    assert memory == {} and event["all_tasks_exiting"]
    assert len(event["tasks"]) == 2 and all(e["flags_after"] & 4 for e in event["tasks"])


@pytest.mark.parametrize("fault", ["live", "identity", "permission", "new_task", "too_many"])
def test_terminal_proof_failures_remain_blocked(terminal_tasks, monkeypatch, fault):
    paths, nodes, status = terminal_tasks
    if fault == "live":
        nodes[102] = ("R", 8, 0)
    if fault == "identity":
        calls = [0]

        def reused(path):
            calls[0] += 1
            return ("R", 7 if calls[0] == 1 else 9, 4)

        monkeypatch.setattr(personal_proc, "task_identity", reused)
    if fault == "permission":

        def denied(_):
            raise PermissionError

        monkeypatch.setattr(personal_proc, "task_identity", denied)
    if fault == "new_task":
        rounds = [0]

        def tasks(_):
            rounds[0] += 1
            return iter(paths if rounds[0] == 1 else [*paths, Path("/proc/101/task/103")])

        nodes[103] = ("R", 9, 0)
        monkeypatch.setattr(Path, "iterdir", tasks)
    if fault == "too_many":
        paths[:] = [Path(f"/proc/101/task/{pid}") for pid in range(101, 166)]
        nodes.update({pid: ("R", pid, 4) for pid in range(101, 166)})
    with pytest.raises((ValueError, PermissionError)):
        personal_proc.group_memory(101, 7, status, {})


def test_pending_does_not_waive_final_exit_timeout_or_prior_failure(sampled, monkeypatch):
    guard, process, nodes, status = sampled
    status[0] = "Tgid: 101\nState: R\nThreads: 1\n"
    monkeypatch.setattr(guard, "exited_identity", lambda *_: False)
    monkeypatch.setattr(
        personal_watchdog,
        "group_memory",
        lambda *_: (
            {},
            {
                "pid": 101,
                "tgid": 101,
                "starttime": 7,
                "leader_state": "R",
                "threads": 1,
                "all_tasks_exiting": True,
                "tasks": [
                    {
                        "tid": 101,
                        "starttime": 7,
                        "state_before": "R",
                        "state_after": "R",
                        "flags_before": 4,
                        "flags_after": 4,
                        "rss_present": False,
                        "swap_present": False,
                    }
                ],
            },
        ),
    )
    guard.process = process
    guard.sample()
    assert guard.data["process_events"][-1]["state"] == "EXIT_TRANSITION_PENDING"
    assert guard.data["runner_state"] == "RUNNING" and process.returncode is None
    assert guard.data["monitoring_verified"]
    LocalMemoryObservation.model_validate(guard.observation())
    guard.record_failure(PermissionError())
    process.returncode = 0
    nodes.clear()
    assert guard.wait(process, 90) == {"container_exit_code": 70}


def test_live_missing_memory_cannot_be_forgiven_by_immediate_exit0(running, monkeypatch):
    guard, process = running
    process.returncode = None

    def failure():
        guard.sampling_pid = guard.root_pid
        process.returncode = 0
        raise ValueError("PERSONAL_LIVE_MEMORY_FIELDS_MISSING")

    monkeypatch.setattr(guard, "sample", failure)
    with pytest.raises(ValueError, match="MEMORY_FIELDS_MISSING"):
        guard.wait(process, 90)
    assert not guard.data["monitoring_verified"]


def test_historical_observation_json_keeps_old_audit_hash():
    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.contracts.laya_worker import ProcessObservation

    old = {
        "schema_version": "1.0",
        "created_at": "2026-10-20T07:28:40Z",
        "elapsed_ms": 1.0,
        "state": "RUNNING_OBSERVED",
        "pid": 101,
        "tgid": 101,
        "starttime": 7,
        "leader_state": "R",
        "threads": 1,
        "memory_tid": None,
        "memory_tid_starttime": None,
        "rss_present": True,
        "swap_present": True,
        "pidfd_exited": None,
        "popen_exit_code": None,
    }
    assert content_hash(
        ProcessObservation.model_validate(old).model_dump(mode="json")
    ) == content_hash(old)


def test_terminal_pending_cannot_extend_the_existing_deadline(sampled, monkeypatch):
    from adaptive_agent_harness.advisor import personal_worker

    guard, process, _, _ = sampled
    clock = [0.0]
    monkeypatch.setattr(personal_worker.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(personal_worker.time, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))
    monkeypatch.setattr(guard, "sample", lambda: guard.trace("EXIT_TRANSITION_PENDING", pid=101))
    assert guard.wait(process, 0.05) == {"timeout": True}
    assert clock[0] == 0.05 and guard.data["termination_reason"] == "TIMEOUT"
