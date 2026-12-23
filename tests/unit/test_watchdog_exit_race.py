"""Exit-boundary proofs with fake /proc and tiny model-free subprocesses only."""

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.unit.test_interactive_harness import approve
from tests.unit.test_personal_choice_workflow import ChoiceBackend
from tests.unit.test_personal_choice_workflow import choice as choice_fixture
from tests.unit.test_personal_laya import personal as personal_fixture

from adaptive_agent_harness.advisor import personal_watchdog as watcher
from adaptive_agent_harness.advisor.personal_worker import PersonalLayaChoiceExecutor
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.laya_worker import LocalMemoryObservation
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

personal = personal_fixture
choice = choice_fixture


@pytest.fixture
def sampled(monkeypatch):
    plan = SimpleNamespace(
        ram_bytes=3 * 1024**3, memory_poll_seconds=0.05, reserve_headroom_bytes=1024**3
    )
    guard = watcher.RssMemoryWatchdog(plan)
    node = {"start": 7, "parent": 1, "group": 101, "zombie": False}
    nodes = {101: node}
    status = ["VmRSS: 1024 kB\nVmSwap: 0 kB\n"]
    monkeypatch.setattr(watcher, "process_table", lambda: nodes)
    monkeypatch.setattr(watcher, "system_memory", lambda: (5 * 1024**3, 0))
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_k: status[0])
    guard.create()
    guard.attach(101)
    assert guard.data["samples"] == 1 and guard.root_memory_observed

    class Process:
        pid = 101
        returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout):
            assert 0 < timeout <= 0.05
            self.returncode = 0
            nodes.clear()
            return 0

    process = Process()
    monkeypatch.setattr(guard, "exited_identity", lambda *_: not nodes)
    return guard, process, nodes, status


def test_missing_fields_before_exit_signal_are_confirmed_not_failed(sampled):
    guard, process, nodes, status = sampled
    status[0] = "State: R\n"  # exit occurs after memory read, before runner exit recheck

    def exiting(*_):
        process.returncode = 0
        nodes.clear()
        return True

    guard.exited_identity = exiting
    assert guard.wait(process, 90) == {"container_exit_code": 0}
    assert guard.data["exit_race_confirmed"]
    assert guard.data["lifecycle_status"] == "EXITED_CLEANLY"
    assert guard.data["monitoring_verified"]
    assert guard.data.get("termination_reason") is None
    assert guard.data["peak_tree_rss_plus_swap_bytes"] == 1024**2
    LocalMemoryObservation.model_validate(guard.observation())


def test_proc_disappears_after_known_exit(sampled):
    guard, process, nodes, _ = sampled
    process.returncode = 0
    nodes.clear()
    assert guard.wait(process, 90) == {"container_exit_code": 0}
    assert guard.data["lifecycle_status"] == "EXITED_CLEANLY"


def test_missing_fields_while_still_running_fail_closed(sampled):
    guard, process, nodes, status = sampled
    status[0] = "State: R\n"

    def alive(timeout):
        assert timeout <= 0.05
        raise subprocess.TimeoutExpired("fixture", timeout)

    process.wait = alive
    with pytest.raises(ValueError, match="LIVE_MEMORY_FIELDS_MISSING"):
        guard.wait(process, 90)
    assert guard.data["lifecycle_status"] == "OBSERVATION_FAILED_WHILE_RUNNING"
    assert guard.data["termination_reason"] == "OBSERVATION_FAILED"
    assert not guard.data["monitoring_verified"]
    process.returncode = 0
    nodes.clear()
    # Later exit 0 cannot erase the already failed monitoring history.
    assert guard.wait(process, 90) == {"container_exit_code": 70}


def test_access_denied_is_never_treated_as_exit(sampled, monkeypatch):
    guard, process, _, _ = sampled

    def denied(*_a, **_k):
        raise PermissionError

    monkeypatch.setattr(Path, "read_text", denied)
    with pytest.raises(PermissionError):
        guard.wait(process, 90)
    assert guard.data["lifecycle_status"] == "OBSERVATION_FAILED_WHILE_RUNNING"
    assert process.returncode is None


@pytest.mark.parametrize("during_wait", [False, True])
def test_reused_pid_never_counts_as_clean_exit(sampled, monkeypatch, during_wait):
    guard, process, nodes, status = sampled
    monkeypatch.setattr(
        guard, "exited_identity", watcher.RssMemoryWatchdog.exited_identity.__get__(guard)
    )
    if during_wait:
        status[0] = "State: R\n"
        monkeypatch.setattr(guard, "exited_identity", lambda *_: False)

        def replaced(*_):
            process.returncode = 0
            nodes[101]["start"] = 8
            return False

        guard.exited_identity = replaced
        monkeypatch.setattr(watcher.os, "pidfd_open", lambda _: os.open(os.devnull, os.O_RDONLY))
    else:
        nodes[101]["start"] = 8
    with pytest.raises(ValueError, match="IDENTITY_CHANGED"):
        guard.wait(process, 90)
    assert guard.data["lifecycle_status"] == "PID_IDENTITY_CHANGED"


def test_exit_zero_without_live_sample_cannot_succeed(sampled):
    guard, process, nodes, _ = sampled
    guard.root_memory_observed = False
    guard.data["samples"] = 0
    process.returncode = 0
    nodes.clear()
    with pytest.raises(ValueError, match="EXIT_UNVERIFIED"):
        guard.wait(process, 90)
    assert not guard.data["monitoring_verified"]


def test_exit_zero_does_not_erase_threshold_breach(sampled):
    guard, process, nodes, _ = sampled
    guard.data["termination_reason"] = "RSS_THRESHOLD_EXCEEDED"
    process.returncode = 0
    nodes.clear()
    assert guard.wait(process, 90) == {"memory_threshold_exceeded": True}
    assert guard.data["lifecycle_status"] == "MEMORY_LIMIT_EXCEEDED"


@pytest.mark.parametrize("code", [1, -9, 73])
def test_error_exit_not_clean_exit(sampled, code):
    guard, process, nodes, _ = sampled
    process.returncode = code
    nodes.clear()
    assert guard.wait(process, 90) == {"container_exit_code": code}
    assert guard.data["lifecycle_status"] == "EXITED_WITH_ERROR"


def test_timeout_is_distinct_from_observation_error(sampled, monkeypatch):
    guard, process, _, _ = sampled
    ticks = iter((0, 91))
    monkeypatch.setattr(watcher.time, "monotonic", lambda: next(ticks))
    assert guard.wait(process, 90) == {"timeout": True}
    assert guard.data["lifecycle_status"] == "EXITED_AFTER_TIMEOUT"


@pytest.mark.parametrize("fault", ["input_hash", "model_hash", "schema", "memory", "children"])
def test_exit_zero_does_not_bypass_result_or_cleanup_checks(choice, fault):
    request, manager, admission, _ = choice

    class Backend(ChoiceBackend):
        def run(self, request, stage):
            report = super().run(request, stage)
            assert report["container_exit_code"] == 0
            if fault == "input_hash":
                report["worker_output"]["input_sha256"] = "0" * 64
            elif fault == "model_hash":
                report["worker_output"]["model_sha256"] = "0" * 64
            elif fault == "schema":
                report["worker_output"]["scores"][0]["raw_score"] = float("nan")
            elif fault == "memory":
                report["memory_threshold_exceeded"] = True
                report["local_memory_observation"]["termination_reason"] = "RSS_THRESHOLD_EXCEEDED"
            else:
                report["cleanup_verified"] = False
            return report

    receipt = PersonalLayaChoiceExecutor(manager, backend=Backend(), admission=admission).run(
        request, approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    )
    assert receipt.status != "SUCCESS" and receipt.output is None
    if fault == "children":
        assert receipt.status == "BLOCKED" and receipt.reservation_held


def test_checkpoint_failure_cannot_enable_second_execution(choice, monkeypatch):
    request, manager, admission, _ = choice
    backend = ChoiceBackend()
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    executor = PersonalLayaChoiceExecutor(manager, backend=backend, admission=admission)
    real_save = SQLiteHarnessStateStore.save

    def fail_checkpoint(self, state, *, operation):
        if operation == "CHECKPOINT":
            raise OSError("fixture checkpoint failure")
        return real_save(self, state, operation=operation)

    monkeypatch.setattr(SQLiteHarnessStateStore, "save", fail_checkpoint)
    with pytest.raises(OSError, match="checkpoint"):
        executor.run(request, approval)
    with SQLiteHarnessStateStore(request.ledger_path, read_only=True) as store:
        assert store.load().held_request == request.plan.request_id
    with pytest.raises(ValueError, match="TERMINATION_UNKNOWN|OUTPUT_CONFLICT|ALREADY_ATTEMPTED"):
        executor.run(request, approval)
    assert backend.calls == 1


def test_model_free_exit_and_cleanup(sampled):
    guard, process, nodes, _ = sampled
    process.returncode = 0
    nodes.clear()
    assert guard.wait(process, 3) == {"container_exit_code": 0}
    assert guard.data["lifecycle_status"] == "EXITED_CLEANLY"
    assert guard.root_memory_observed and guard.data["samples"] > 0
    assert guard.cleanup()
