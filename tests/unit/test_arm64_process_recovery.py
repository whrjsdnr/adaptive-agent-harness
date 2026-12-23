import io
import json
import os
import resource
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts import run_arm64_materialization as runner
from tests.unit.test_arm64_materialization_review import fixture_review as fixture_review


def test_uid_290_tasks_can_bootstrap_but_inherited_128_cannot(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    (proc / "1").mkdir(parents=True)
    (proc / "self").mkdir()
    (proc / "1/status").write_text(f"Uid:\t{os.getuid()} 0 0 0\nThreads:\t290\n")
    (proc / "self/cgroup").write_text("0::/project\n")
    cg = tmp_path / "cgroup"
    (cg / "project").mkdir(parents=True)
    (cg / "project/pids.max").write_text("128")
    (cg / "project/pids.current").write_text("1")
    monkeypatch.setattr(resource, "getrlimit", lambda key: (1000000, 1000000))
    result = runner.process_budget(proc, cg)
    assert result["uid_tasks"] == 290 and result["worker_nproc"] == 128
    monkeypatch.setattr(resource, "getrlimit", lambda key: (128, 128))
    with pytest.raises(ValueError, match="UID_TASK_BUDGET"):
        runner.process_budget(proc, cg)
    monkeypatch.setattr(resource, "getrlimit", lambda key: (1000000, 1000000))
    (cg / "project/pids.current").write_text("127")
    with pytest.raises(ValueError, match="CGROUP_PID_BUDGET"):
        runner.process_budget(proc, cg)


def test_bootstrap_insufficient_never_claims_session(fixture_review, monkeypatch):
    path, sha, authorization = fixture_review

    def reject():
        raise ValueError("ROOTFS_BOOTSTRAP_UID_TASK_BUDGET")

    monkeypatch.setattr(runner, "process_budget", reject)
    with pytest.raises(ValueError, match="UID_TASK_BUDGET"):
        runner.execute(path, sha, authorization)
    assert not (path.parent / "execution").exists()


@pytest.mark.parametrize("attack", ["none", "limits", "spawn"])
def test_one_prestarted_child_ack_limits_and_cleanup(tmp_path, monkeypatch, attack):
    scope = {
        "restore_command": ["fixture-only"],
        "project_root": str(Path.cwd()),
        "resources": {"fixed": 128},
    }
    created = []

    class Process:
        pid = 12345
        returncode = None

        def __init__(self, args, **kw):
            if attack == "spawn":
                raise BlockingIOError(11, "fixture resource failure")
            assert kw["start_new_session"] and kw["env"]["AAH_ROOTFS_REVIEW_SHA256"] == "a" * 64
            self.stdin = io.BytesIO()
            self.out = kw["stdout"]
            observed = scope["resources"] if attack != "limits" else {"fixed": 129}
            self.out.write(
                (
                    json.dumps(
                        {
                            "status": "READY_FOR_STAGE",
                            "pid": self.pid,
                            "limits": {"observed": observed},
                        }
                    )
                    + "\n"
                ).encode()
            )
            self.out.flush()
            created.append(self)

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = -15

    def observe(process, **kw):
        if process.returncode is None:
            process.out.seek(0, 2)
            process.out.write(b'{"verified":true,"read_only":true,"guest_execution":false}\n')
            process.out.flush()
            process.returncode = 0
        return {"first_failure": None, "cleanup_verified": True, "returncode": process.returncode}

    monkeypatch.setattr(runner.subprocess, "Popen", Process)
    monkeypatch.setattr(runner, "observe_owned_process", observe)
    if attack != "none":
        with pytest.raises((ValueError, BlockingIOError)):
            runner.PrestartedRestore(tmp_path / "review.json", scope, lambda: None, "a" * 64)
        assert all(p.poll() is not None for p in created)
    else:
        with runner.PrestartedRestore(
            tmp_path / "review.json", scope, lambda: None, "a" * 64
        ) as worker:
            result = worker.finish()
            assert result["separate_process"] and result["cleanup"]["cleanup_verified"]
        assert len(created) == 1


def test_await_stage_never_reads_until_limits_ack_and_valid_trigger(
    fixture_review, monkeypatch, capsys
):
    path, sha, _ = fixture_review
    calls = []
    monkeypatch.setenv("AAH_ROOTFS_REVIEW_SHA256", sha)
    monkeypatch.setattr(runner, "apply_limits", lambda c: calls.append("limits") or {"observed": c})
    monkeypatch.setattr(runner.sys, "stdin", SimpleNamespace(fileno=lambda: 123))
    monkeypatch.setattr(runner.os, "read", lambda *a: b"RESTORE\n")
    monkeypatch.setattr(runner.select, "select", lambda *a: ([runner.sys.stdin], [], []))

    def restore(root, stage=False):
        assert stage and calls == ["limits"]
        calls.append("restore")
        return {"verified": True, "read_only": True, "guest_execution": False}

    monkeypatch.setattr(runner, "restore", restore)
    runner.await_stage(path.parent / "execution", path)
    lines = capsys.readouterr().out.splitlines()
    assert json.loads(lines[0])["status"] == "READY_FOR_STAGE"
    assert json.loads(lines[1])["verified"] and calls == ["limits", "restore"]
