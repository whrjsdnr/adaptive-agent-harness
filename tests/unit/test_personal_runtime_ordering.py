"""Process completion is checked before sampling; memory failures stay fail-closed."""

from types import SimpleNamespace

import pytest
from tests.unit.test_personal_choice_workflow import choice as choice_fixture
from tests.unit.test_personal_laya import personal as personal_fixture

from adaptive_agent_harness.advisor import personal_watchdog as watcher

personal = personal_fixture
choice = choice_fixture


@pytest.fixture
def running(monkeypatch):
    guard = watcher.RssMemoryWatchdog(
        SimpleNamespace(
            ram_bytes=3 * 1024**3,
            memory_poll_seconds=0.05,
            reserve_headroom_bytes=1024**3,
        )
    )
    guard.root_pid = 101
    guard.identities = {101: 7}
    guard.root_memory_observed = True
    guard.verified = True
    guard.data.update(monitoring_verified=True, samples=3, peak_tree_rss_plus_swap_bytes=1024)
    node = {"start": 7, "parent": 1, "group": 101, "zombie": False}
    monkeypatch.setattr(watcher, "process_table", lambda: {101: node})
    process = SimpleNamespace(pid=101, returncode=0)
    process.poll = lambda: process.returncode
    return guard, process


def test_completed_result_never_requires_final_proc_memory_sample(running, monkeypatch):
    guard, process = running

    def vanished():
        raise FileNotFoundError("proc has disappeared after waitpid exit0")

    monkeypatch.setattr(guard, "sample", vanished)
    assert guard.wait(process, 90) == {"container_exit_code": 0}
    assert guard.data["monitoring_verified"]


def test_exit_during_sample_is_resolved_by_owned_process_status(running, monkeypatch):
    guard, process = running
    process.returncode = None

    def exiting():
        guard.sampling_pid = guard.root_pid
        process.returncode = 0
        raise FileNotFoundError

    monkeypatch.setattr(guard, "sample", exiting)
    assert guard.wait(process, 90) == {"container_exit_code": 0}
    assert guard.data["monitoring_verified"]


@pytest.mark.parametrize(
    "failure",
    [
        PermissionError(),
        ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED"),
        ValueError("PERSONAL_LIVE_MEMORY_FIELDS_MISSING"),
    ],
)
def test_running_failure_never_becomes_accepted_exit(running, monkeypatch, failure):
    guard, process = running
    process.returncode = None

    def broken():
        raise failure

    monkeypatch.setattr(guard, "sample", broken)
    with pytest.raises((OSError, ValueError)):
        guard.wait(process, 90)
    process.returncode = 0
    assert guard.wait(process, 90) == {"container_exit_code": 70}
    assert not guard.data["monitoring_verified"]


@pytest.mark.parametrize(
    "fault", [None, "terminal", "result_hash", "invalid_json", "observation", "cleanup"]
)
def test_personal_runner_to_reasoning_support(choice, tmp_path, monkeypatch, fault):
    """Actual Personal backend/validator/store, inert Popen and tiny fixture files."""
    import json
    import os
    import subprocess
    from pathlib import Path

    from tests.unit.test_interactive_harness import approve
    from tests.unit.test_personal_choice_workflow import ChoiceBackend

    from adaptive_agent_harness.advisor.choice_workflow import completed_choice_support
    from adaptive_agent_harness.advisor.personal_worker import (
        LocalLayaProcessBackend,
        PersonalLayaChoiceExecutor,
    )
    from adaptive_agent_harness.contracts.integration import IntegrationAction
    from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

    request, manager, admission, cfg = choice
    node = {"start": 7, "parent": 1, "group": 999999, "zombie": False}
    nodes = {999999: node}
    monkeypatch.setattr(watcher, "process_table", lambda: nodes)
    monkeypatch.setattr(watcher, "system_memory", lambda: (5 * 1024**3, 0))
    monkeypatch.setattr(watcher.os, "pidfd_open", lambda _: os.open(os.devnull, os.O_RDONLY))
    real_read = Path.read_text
    reads = []
    processes = []

    def read_status(path, *args, **kwargs):
        if str(path) == "/proc/999999/status":
            reads.append(str(path))
            if len(reads) > 1:
                if fault == "terminal":
                    return "Tgid: 999999\nState: R\nThreads: 1\n"
                if fault == "observation":
                    raise PermissionError
                raise FileNotFoundError
            return "VmRSS: 1024 kB\nVmSwap: 0 kB\n"
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_status)

    class Process:
        pid = 999999
        returncode = None

        def __init__(self, argv, **kwargs):
            processes.append(self)
            self.gate = os.dup(kwargs["pass_fds"][0])
            self.output = kwargs["stdout"]
            self.stage = Path(kwargs["cwd"])

        def poll(self):
            if self.returncode is not None:
                return self.returncode
            if getattr(self, "written", False):
                self.returncode = 0
                return 0
            if self.gate is not None:
                assert os.read(self.gate, 1) == b"1"
                os.close(self.gate)
                self.gate = None
            if fault == "observation":
                return None
            payload = ChoiceBackend().run(request, self.stage)["worker_output"]
            if fault == "result_hash":
                payload["input_sha256"] = "0" * 64
            self.output.write(
                b"broken JSON" if fault == "invalid_json" else json.dumps(payload).encode()
            )
            self.output.flush()
            if fault == "terminal":
                self.written = True
                return None
            self.returncode = 0
            # /proc identity remains stale until cleanup; exit authority is Popen.
            return 0

        def kill(self):
            if self.gate is not None:
                os.close(self.gate)
                self.gate = None
            if self.returncode is None:
                self.returncode = -9
            node["zombie"] = True

        def wait(self, **_):
            return self.returncode

    monkeypatch.setattr(subprocess, "Popen", Process)
    monkeypatch.setattr(watcher.signal, "pidfd_send_signal", lambda *_: processes[-1].kill())
    if fault == "cleanup":
        monkeypatch.setattr(watcher.RssMemoryWatchdog, "cleanup", lambda *_a, **_k: False)
    if fault == "terminal":
        monkeypatch.setattr(watcher.RssMemoryWatchdog, "exited_identity", lambda *_: False)
        monkeypatch.setattr(
            watcher,
            "group_memory",
            lambda *_: (
                {},
                {
                    "pid": 999999,
                    "tgid": 999999,
                    "starttime": 7,
                    "threads": 1,
                    "all_tasks_exiting": True,
                    "tasks": [
                        {
                            "tid": 999999,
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
    backend = LocalLayaProcessBackend()
    executor = PersonalLayaChoiceExecutor(manager, backend=backend, admission=admission)
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    receipt = executor.run(request, approval)
    if fault in (None, "terminal"):
        assert receipt.status == "SUCCESS"
        assert len(reads) == (2 if fault == "terminal" else 1)
        if fault == "terminal":
            assert any(
                e.state == "EXIT_TRANSITION_PENDING"
                for e in receipt.local_memory_observation.process_events
            )
        assert receipt.local_memory_observation.runner_state == "COMPLETED"
        record, support = completed_choice_support(request, receipt, cfg)
        assert support.choice_signal == receipt.output.choice_signal
        assert len(support.scores) == 3 and not support.execution_authority
        assert record.selected_candidate_id is None
    else:
        assert receipt.status != "SUCCESS" and receipt.output is None
        assert receipt.local_memory_observation is not None  # decoding errors keep observations
        if fault == "cleanup":
            assert receipt.reservation_held
    with SQLiteHarnessStateStore(request.ledger_path, read_only=True) as store:
        assert store.load().receipts[-1] == receipt
    with pytest.raises(ValueError, match="ALREADY_ATTEMPTED|OUTPUT_CONFLICT|TERMINATION_UNKNOWN"):
        executor.run(request, approval)
    assert len(processes) == 1


def test_runner_uses_remaining_host_deadline_without_restarting_it(running, monkeypatch):
    from adaptive_agent_harness.advisor import personal_worker

    guard, process = running
    process.returncode = None
    monkeypatch.setattr(personal_worker.signal, "getitimer", lambda _: (2.0, 0))
    ticks = iter((0, 3))
    monkeypatch.setattr(personal_worker.time, "monotonic", lambda: next(ticks))
    assert guard.wait(process, 90) == {"timeout": True}
    assert guard.data["runner_state"] == "TIMEOUT"
