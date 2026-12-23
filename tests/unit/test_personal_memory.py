"""Filesystem cgroup-interface fixtures, not proof of kernel memory enforcement."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from tests.unit.test_interactive_harness import approve
from tests.unit.test_personal_laya import PersonalMock
from tests.unit.test_personal_laya import personal as personal_fixture

from adaptive_agent_harness.advisor import personal_memory as memory
from adaptive_agent_harness.advisor.personal_worker import (
    LocalLayaProcessBackend,
    PersonalLayaWorkerExecutor,
)
from adaptive_agent_harness.contracts.integration import IntegrationAction
from adaptive_agent_harness.contracts.personal_laya import PersonalLayaPlan
from adaptive_agent_harness.storage.harness_state import SQLiteHarnessStateStore

personal = personal_fixture


@pytest.fixture
def cgroup(tmp_path, monkeypatch):
    parent = tmp_path / "delegated"
    parent.mkdir(mode=0o700)
    (parent / "cgroup.subtree_control").write_text("memory")
    monkeypatch.setattr(memory, "CGROUP_ROOT", tmp_path)
    mkdir, rmdir = os.mkdir, os.rmdir

    def create(name, mode=0o777, *, dir_fd=None):
        mkdir(name, mode, dir_fd=dir_fd)
        if dir_fd is not None and str(name).startswith("aah-laya-"):
            root = parent / name
            for key, value in {
                "cgroup.type": "domain",
                "cgroup.procs": "",
                "cgroup.events": "populated 0\nfrozen 0",
                "cgroup.kill": "",
                "memory.max": "max",
                "memory.swap.max": "0",
                "memory.oom.group": "0",
                "memory.current": "0",
                "memory.peak": "0",
                "memory.events": "max 0\noom 0\noom_kill 0\noom_group_kill 0",
            }.items():
                (root / key).write_text(value)

    def remove(name, *, dir_fd=None):
        if dir_fd is not None and str(name).startswith("aah-laya-"):
            for p in (parent / name).iterdir():
                p.unlink()
        rmdir(name, dir_fd=dir_fd)

    monkeypatch.setattr(os, "mkdir", create)
    monkeypatch.setattr(os, "rmdir", remove)
    return memory.PersonalMemoryCgroup(str(parent), uuid4()), parent


def test_exact_limits_membership_oom_and_cleanup(cgroup):
    group, parent = cgroup
    group.create()
    root = parent / group.name
    assert (root / "memory.max").read_text() == "2147483648"
    assert (root / "memory.swap.max").read_text() == "0"
    assert (root / "memory.oom.group").read_text() == "1"
    assert group.before["current_bytes"] == 0
    group.attach(123)
    (root / "memory.events").write_text("max 8\noom 1\noom_kill 1")
    (root / "memory.peak").write_text("2147483648")
    after = group.snapshot()
    assert after["events"]["oom_kill"] - group.before["events"]["oom_kill"] == 1
    assert after["peak_bytes"] == memory.RAM_BYTES
    assert group.cleanup() and not root.exists()


@pytest.mark.parametrize("failure", ["create", "limit", "readback", "attach"])
def test_setup_failures_never_allow_execution(cgroup, monkeypatch, failure):
    group, _ = cgroup
    original_write = group._write
    original_read = group._read
    if failure == "create":

        def fail(*args, **kwargs):
            raise PermissionError()

        monkeypatch.setattr(os, "mkdir", fail)
    elif failure == "limit":

        def fail(name, value):
            if name == "memory.max":
                raise PermissionError()
            original_write(name, value)

        monkeypatch.setattr(group, "_write", fail)
    elif failure == "readback":
        monkeypatch.setattr(
            group, "_read", lambda n: "max" if n == "memory.max" else original_read(n)
        )
    with pytest.raises((ValueError, OSError)):
        group.create()
        assert failure == "attach"
        monkeypatch.setattr(
            group, "_read", lambda n: "" if n == "cgroup.procs" else original_read(n)
        )
        group.attach(123)
    assert group.cleanup()


def test_remaining_descendant_preserves_group(cgroup, monkeypatch):
    group, parent = cgroup
    group.create()
    (parent / group.name / "cgroup.events").write_text("populated 1")
    times = iter((0, 6))
    monkeypatch.setattr(memory.time, "monotonic", lambda: next(times))
    assert not group.cleanup()
    assert (parent / group.name).exists()


def test_undelegated_controller_and_symlink_are_rejected(cgroup):
    group, parent = cgroup
    (parent / "cgroup.subtree_control").write_text("")
    with pytest.raises(ValueError, match="NOT_DELEGATED"):
        group.create()
    assert group.cleanup()
    assert list(parent.iterdir()) == [parent / "cgroup.subtree_control"]


def test_linked_control_file_is_not_followed(cgroup):
    group, parent = cgroup
    group.create()
    target = parent / "untouched"
    target.write_text("unchanged")
    control = parent / group.name / "memory.max"
    control.unlink()
    control.symlink_to(target)
    with pytest.raises(OSError):
        group.attach(123)
    assert target.read_text() == "unchanged"
    assert group.cleanup()


def test_missing_delegation_blocks_before_popen(personal, tmp_path, monkeypatch):
    request = personal[0]
    stage = tmp_path / "memory-stage"
    (stage / "input").mkdir(parents=True)

    def never(*args, **kwargs):
        pytest.fail("process must not start without a delegated cgroup")

    monkeypatch.setattr("subprocess.Popen", never)
    report = LocalLayaProcessBackend().run(request, stage)
    assert report["container_exit_code"] == 70
    assert report["cleanup_verified"]
    assert not report["memory_observation"]["enforced"]


@pytest.mark.parametrize(
    "change", [{"ram_bytes": 3 * 1024**3}, {"memory_enforcement": "OBSERVATION_ONLY"}]
)
def test_memory_policy_cannot_be_relaxed(personal, change):
    with pytest.raises(ValidationError):
        PersonalLayaPlan.model_validate({**personal[0].plan.model_dump(), **change})


def test_duplicate_cgroup_is_not_reused(cgroup):
    group, parent = cgroup
    group.create()
    duplicate = memory.PersonalMemoryCgroup(str(parent), group.name.removeprefix("aah-laya-"))
    with pytest.raises(FileExistsError):
        duplicate.create()
    assert duplicate.cleanup()
    assert (parent / group.name).exists()
    assert group.cleanup()


def test_expired_or_changed_scope_cannot_create_cgroup(personal):
    request, manager, admission, _ = personal
    backend = PersonalMock()
    executor = PersonalLayaWorkerExecutor(manager, backend=backend, admission=admission)
    approval = approve(request.model_dump(mode="json"), IntegrationAction.TOOL)
    expired = approval.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    with pytest.raises(ValueError, match="EXPIRED"):
        executor.run(request, expired)
    changed = request.model_copy(
        update={"plan": request.plan.model_copy(update={"cgroup_parent": "/sys/fs/cgroup/other"})}
    )
    with pytest.raises(ValueError, match="SCOPE_MISMATCH"):
        executor.run(changed, approval)
    assert backend.calls == 0


def test_memory_evidence_is_in_receipt_and_sqlite_audit(personal):
    request, manager, admission, _ = personal

    class OOMBackend(PersonalMock):
        def run(self, request, stage):
            report = super().run(request, stage)
            report["memory_observation"].update(
                before={"current_bytes": 0, "peak_bytes": 0, "events": {"oom_kill": 0}},
                after={
                    "current_bytes": 0,
                    "peak_bytes": 2147483648,
                    "events": {"oom_kill": 1},
                },
            )
            return report

    receipt = PersonalLayaWorkerExecutor(
        manager, backend=OOMBackend("oom"), admission=admission
    ).run(request, approve(request.model_dump(mode="json"), IntegrationAction.TOOL))
    assert receipt.status == "OOM" and receipt.output is None
    assert receipt.memory_observation.after.events["oom_kill"] == 1
    with SQLiteHarnessStateStore(request.ledger_path, read_only=True) as store:
        saved = store.load()
    assert saved.receipts[-1] == receipt
    assert saved.reports.audit[-1].result_sha256
    assert manager.resource_snapshot().reserved_ram_bytes == 0


def test_child_cannot_import_worker_without_parent_release(monkeypatch):
    from adaptive_agent_harness.advisor.personal_entry import main

    read_fd, write_fd = os.pipe()
    os.close(write_fd)
    monkeypatch.setenv("AAH_LAYA_START_FD", str(read_fd))
    with pytest.raises(ValueError, match="MEMORY_GATE_DENIED"):
        main()
