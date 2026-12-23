"""Unprivileged watcher fixtures: no models, systemd, sudo, cgroups or network."""

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from tests.unit.test_interactive_harness import approve
from tests.unit.test_personal_laya import PersonalMock
from tests.unit.test_personal_laya import personal as personal_fixture

from adaptive_agent_harness.advisor import personal_watchdog as watcher
from adaptive_agent_harness.advisor.personal_worker import (
    LocalLayaProcessBackend,
    PersonalLayaWorkerExecutor,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.personal_laya import PersonalLayaPlan
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

personal = personal_fixture


@pytest.fixture
def local(personal):
    request, manager, admission, old = personal
    plan = PersonalLayaPlan.model_validate(
        {
            **request.plan.model_dump(),
            "mode": "PERSONAL_LOCAL",
            "memory_enforcement": "RSS_WATCHDOG",
            "cgroup_parent": None,
        }
    )
    return request.model_copy(update={"plan": plan}), manager, admission, old


def test_modes_and_old_approval_cannot_cross(local, personal):
    request, manager, admission, _ = local
    assert PersonalLayaPlan.model_fields["mode"].default == "PERSONAL_LOCAL"
    backend = PersonalMock()
    executor = PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission)
    old_approval = approve(personal[0].model_dump(mode="json"), IntegrationAction.TOOL)
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        executor.run(request, old_approval)
    for mode, enforcement, group in [
        ("MANAGED", "RSS_WATCHDOG", None),
        ("PERSONAL_LOCAL", "CGROUP_V2", None),
        ("PERSONAL_LOCAL", "RSS_WATCHDOG", "/sys/fs/cgroup/anything"),
        ("PERSONAL_ENFORCED", "RSS_WATCHDOG", None),
    ]:
        with pytest.raises(ValidationError):
            PersonalLayaPlan.model_validate(
                {
                    **request.plan.model_dump(),
                    "mode": mode,
                    "memory_enforcement": enforcement,
                    "cgroup_parent": group,
                }
            )
    assert backend.calls == 0


@pytest.mark.parametrize(
    "mode,status",
    [
        ("ok", "SUCCESS"),
        ("limit", "MEMORY_LIMIT_EXCEEDED"),
        ("timeout", "TIMEOUT"),
        ("oom", "OOM"),
        ("abnormal", "PROCESS_FAILED"),
        ("observation", "BLOCKED"),
        ("cleanup", "BLOCKED"),
    ],
)
def test_local_receipt_audit_and_failure_classification(local, mode, status):
    request, manager, admission, _ = local
    before = request.context.model_dump_json()

    class Backend(PersonalMock):
        def run(self, request, stage):
            report = super().run(request, stage)
            memory = report["local_memory_observation"]
            report["oom_killed"] = False
            if mode == "limit":
                report["memory_threshold_exceeded"] = True
                memory["termination_reason"] = "RSS_THRESHOLD_EXCEEDED"
            elif mode == "oom":
                report["container_exit_code"] = 71
                memory["oom_status"] = "MEMORY_ERROR_REPORTED"
            elif mode == "abnormal":
                report["container_exit_code"] = -9
            elif mode == "observation":
                memory["monitoring_verified"] = False
                memory["termination_reason"] = "OBSERVATION_FAILED"
            return report

    backend = Backend(mode)
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    receipt = PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission).run(
        request, approval
    )
    assert receipt.status == status and backend.calls == 1
    assert receipt.local_memory_observation.kernel_enforced is False
    assert receipt.memory_observation is None
    assert request.context.model_dump_json() == before
    if mode == "abnormal":
        assert receipt.local_memory_observation.oom_status == "UNKNOWN"
    with SQLiteHarnessStateStore(request.ledger_path, read_only=True) as store:
        state = store.load()
    assert state.receipts[-1] == receipt and len(state.reports.audit) == 2
    with pytest.raises(ValueError, match="ALREADY_ATTEMPTED|OUTPUT_CONFLICT|TERMINATION_UNKNOWN"):
        PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission).run(
            request, approval
        )


@pytest.mark.parametrize("action", [IntegrationAction.CONNECT, IntegrationAction.PACKAGE])
def test_local_still_requires_tool(local, action):
    request, manager, admission, _ = local
    backend = PersonalMock()
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission).run(
            request, approve(request.model_dump(mode="json"), action)
        )
    assert backend.calls == 0


def test_expired_local_approval_never_starts(local):
    request, manager, admission, _ = local
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL).model_copy(
        update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
    )
    with pytest.raises(ValueError, match="EXPIRED"):
        PersonalLayaWorkerExecutor(manager, backend=PersonalMock(), admission=admission).run(
            request, approval
        )


def test_low_available_memory_blocks_before_any_child(local, tmp_path, monkeypatch):
    stage = tmp_path / "local-stage"
    (stage / "input").mkdir(parents=True)
    monkeypatch.setattr(watcher, "system_memory", lambda: (1024, 0))
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: pytest.fail("must not start"))
    report = LocalLayaProcessBackend().run(local[0], stage)
    assert report["container_exit_code"] == 70 and report["cleanup_verified"]
    assert report["local_memory_observation"]["termination_reason"] == "HOST_MEMORY_PRESSURE"


@pytest.mark.parametrize("failure", [None, "timeout", "threshold", "observation"])
def test_backend_starts_without_cgroup_and_records_swap(local, tmp_path, monkeypatch, failure):
    stage = tmp_path / "local-stage"
    (stage / "input").mkdir(parents=True)
    monkeypatch.setattr(
        "adaptive_agent_harness.advisor.personal_worker.PersonalMemoryCgroup",
        lambda *_: pytest.fail("no cgroup in PERSONAL_LOCAL"),
    )
    monkeypatch.setattr(watcher, "system_memory", lambda: (4 * 1024**3, 4096))
    node = {"start": 100, "parent": 1, "group": 999999, "zombie": False}
    monkeypatch.setattr(watcher, "process_table", lambda: {999999: dict(node)})
    read_text = Path.read_text

    def status(path, *args, **kwargs):
        if str(path) == "/proc/999999/status":
            return "VmRSS: 1024 kB\nVmSwap: 4 kB\n"
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", status)
    monkeypatch.setattr(watcher.os, "pidfd_open", lambda _pid: os.open(os.devnull, os.O_RDONLY))
    monkeypatch.setattr(watcher.signal, "pidfd_send_signal", lambda *_a: None)
    if failure:

        def failed_wait(guard, process, timeout):
            if failure == "timeout":
                raise TimeoutError("synthetic deadline")
            if failure == "observation":
                raise ValueError("synthetic observation failure")
            guard.data["termination_reason"] = "RSS_THRESHOLD_EXCEEDED"
            return {"memory_threshold_exceeded": True}

        monkeypatch.setattr(watcher.RssMemoryWatchdog, "wait", failed_wait)

    processes = []

    class Process:
        pid = 999999
        returncode = None

        def __init__(self, argv, **kwargs):
            processes.append(self)
            self.gate = os.dup(kwargs["pass_fds"][0])
            kwargs["stdout"].write(b"{}")
            assert "OPENAI_API_KEY" not in kwargs["env"]

        def poll(self):
            if self.returncode is not None:
                return self.returncode
            if failure:
                return None  # A failed run remains alive until cleanup signals it.
            assert os.read(self.gate, 1) == b"1"
            os.close(self.gate)
            self.gate = None
            node["zombie"] = True
            self.returncode = 0
            return 0

        def kill(self):
            if self.gate is not None:
                assert os.read(self.gate, 1) == b"1"
                os.close(self.gate)
                self.gate = None
            node["zombie"] = True
            if self.returncode is None:
                self.returncode = -9

        def wait(self, **kwargs):
            return self.returncode

    monkeypatch.setattr(subprocess, "Popen", Process)
    monkeypatch.setattr(watcher.signal, "pidfd_send_signal", lambda *_: processes[-1].kill())
    report = LocalLayaProcessBackend().run(local[0], stage)
    memory = report["local_memory_observation"]
    assert report["cleanup_verified"]
    assert memory["process_exit_code"] == (-9 if failure else 0)
    assert memory["peak_tree_rss_bytes"] == 1024**2
    assert memory["peak_tree_swap_bytes"] == 4096
    assert memory["host_swap_delta_bytes"] == 0
    assert memory["monitoring_verified"] is (failure != "observation")
    assert not memory["kernel_enforced"]
    if failure == "timeout":
        assert report["timeout"] and memory["termination_reason"] == "TIMEOUT"
    elif failure == "threshold":
        assert report["memory_threshold_exceeded"]
    elif failure == "observation":
        assert memory["termination_reason"] == "OBSERVATION_FAILED"


def test_threshold_and_timeout_are_distinct(local, monkeypatch):
    guard = watcher.RssMemoryWatchdog(local[0].plan)
    monkeypatch.setattr(
        guard, "sample", lambda: guard.data.update(termination_reason="RSS_THRESHOLD_EXCEEDED")
    )
    process = SimpleNamespace(poll=lambda: None)
    assert guard.wait(process, 30) == {"memory_threshold_exceeded": True}
    guard.data.pop("termination_reason")
    monkeypatch.setattr(guard, "sample", lambda: None)
    ticks = iter((0, 31))
    monkeypatch.setattr(watcher.time, "monotonic", lambda: next(ticks))
    assert guard.wait(process, 30) == {"timeout": True}


def test_tree_samples_children_swap_and_rejects_pid_reuse(local, monkeypatch):
    guard = watcher.RssMemoryWatchdog(local[0].plan)
    monkeypatch.setattr(watcher, "system_memory", lambda: (4 * 1024**3, 8192))
    nodes = {
        101: {"start": 1, "parent": 1, "group": 101, "zombie": False},
        102: {"start": 2, "parent": 101, "group": 102, "zombie": False},
    }
    monkeypatch.setattr(watcher, "process_table", lambda: nodes)
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_k: "VmRSS: 1048576 kB\nVmSwap: 8 kB\n")
    guard.create()
    guard.attach(101)
    assert guard.data["peak_tree_rss_bytes"] == 2147483648
    assert guard.data["peak_tree_swap_bytes"] == 16384
    assert guard.data["termination_reason"] == "RSS_THRESHOLD_EXCEEDED"
    assert set(guard.identities) == {101, 102}
    nodes[101]["start"] = 100
    with pytest.raises(ValueError, match="IDENTITY_CHANGED"):
        guard.sample()


def test_remaining_descendant_retains_unknown_cleanup(local, monkeypatch):
    guard = watcher.RssMemoryWatchdog(local[0].plan)
    guard.root_pid = 101
    guard.identities = {101: 1}
    node = {"start": 1, "parent": 1, "group": 101, "zombie": False}
    monkeypatch.setattr(guard, "members", lambda: {101: node})
    monkeypatch.setattr(guard, "kill", lambda: None)
    assert not guard.cleanup(deadline=0)


def test_missing_pidfd_blocks_before_loading(local, monkeypatch):
    guard = watcher.RssMemoryWatchdog(local[0].plan)
    monkeypatch.delattr(watcher.os, "pidfd_open")
    with pytest.raises(ValueError, match="PIDFD_UNAVAILABLE"):
        guard.create()
    assert guard.root_pid is None and guard.cleanup()


@pytest.mark.parametrize("exited", [True, False])
def test_exit_between_identity_check_and_memory_fields(local, monkeypatch, exited):
    """An exit race is distinct from unreadable memory of a live process."""
    guard = watcher.RssMemoryWatchdog(local[0].plan)
    guard.data["host_swap_used_before_bytes"] = 0
    node = {"start": 7, "parent": 1, "group": 101, "zombie": False}
    guard.identities[101] = node["start"]
    monkeypatch.setattr(guard, "members", lambda: {101: node})
    monkeypatch.setattr(watcher, "process_table", lambda: {101: node})
    monkeypatch.setattr(watcher, "system_memory", lambda: (4 * 1024**3, 0))
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_k: "State: R\n")
    monkeypatch.setattr(guard, "exited_identity", lambda *_: exited)
    if exited:
        guard.sample()
        assert guard.data["samples"] == 1
        assert guard.data.get("termination_reason") is None
    else:
        with pytest.raises(ValueError, match="LIVE_MEMORY_FIELDS_MISSING"):
            guard.sample()
        assert guard.data["samples"] == 0


@pytest.mark.parametrize("ready,changed", [(True, False), (False, False), (True, True)])
def test_pidfd_exit_proof_rejects_reused_pid(local, monkeypatch, ready, changed):
    guard = watcher.RssMemoryWatchdog(local[0].plan)
    node = {"start": 8 if changed else 7, "zombie": False}
    monkeypatch.setattr(watcher, "process_table", lambda: {101: node})
    monkeypatch.setattr(watcher.os, "pidfd_open", lambda _pid: os.open(os.devnull, os.O_RDONLY))

    class Poll:
        def register(self, fd, event):
            assert fd >= 0 and event == watcher.select.POLLIN

        def poll(self, timeout):
            assert timeout == 0
            return [(1, watcher.select.POLLIN)] if ready else []

    monkeypatch.setattr(watcher.select, "poll", Poll)
    if changed:
        with pytest.raises(ValueError, match="IDENTITY_CHANGED"):
            guard.exited_identity(101, 7)
    else:
        assert guard.exited_identity(101, 7) is ready


def test_process_already_reaped_requires_identity_absent(local, monkeypatch):
    guard = watcher.RssMemoryWatchdog(local[0].plan)

    def missing(_pid):
        raise ProcessLookupError

    monkeypatch.setattr(watcher.os, "pidfd_open", missing)
    monkeypatch.setattr(watcher, "process_table", lambda: {})
    assert guard.exited_identity(101, 7)
    monkeypatch.setattr(watcher, "process_table", lambda: {101: {"start": 7, "zombie": False}})
    assert not guard.exited_identity(101, 7)


def test_pidfd_permission_failure_is_not_exit(local, monkeypatch):
    guard = watcher.RssMemoryWatchdog(local[0].plan)

    def forbidden(_pid):
        raise PermissionError

    monkeypatch.setattr(watcher.os, "pidfd_open", forbidden)
    with pytest.raises(PermissionError):
        guard.exited_identity(101, 7)
