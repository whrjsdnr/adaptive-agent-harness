"""Process lifecycle over synthetic Wheels; no real payload or Agent execution."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from scripts import prepare_wheel_payload_policy_review as prep
from scripts import run_wheel_payload_materialization as runner
from tests.unit.test_wheel_payload_policy import grant
from tests.unit.test_wheel_runtime_materialization import bundle as bundle

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.vision_packaging import materialize_wheel_runtime_payload


def packet(bundle, tmp_path, *, independent_io=False):
    old, plan, *_ = bundle
    materialize_wheel_runtime_payload(old, plan, authorize=lambda _: True, observe=lambda *_: None)
    result = prep.prepare(
        tmp_path / "supervised-review",
        source_plan=plan,
        synthetic=True,
        resume_source=old,
        checkpoint_every=64 if independent_io else 2,
        supervised=True,
        resource_aware=independent_io,
        independent_io_observation=independent_io,
        readiness_wait_seconds=60 if independent_io else 0,
        memory_profile="INERT_DEV_TEST_C20" if independent_io else "LEGACY10",
    )
    path = tmp_path / "supervised-review/review-final/execution-approval-request.json"
    review = json.loads(path.read_text())
    auth = {
        "grants": [
            grant(role, subject, result["review_sha256"], review["scope"]["expires_at"]).model_dump(
                mode="json"
            )
            for role, subject in review["approval_subjects"].items()
        ]
    }
    authpath = path.parent / "authorization.json"
    authpath.write_text(json.dumps(auth))
    return path, result["review_sha256"], authpath


@pytest.mark.rootfs_observer_fixture
@pytest.mark.parametrize("independent_io", [False, True])
def test_supervised_synthetic_resume_and_independent_checkpoint_restore(
    bundle, tmp_path, independent_io
):
    path, digest, auth = packet(bundle, tmp_path, independent_io=independent_io)
    argv = [
        sys.executable,
        "-m",
        "scripts.supervise_wheel_payload_materialization",
        "--review",
        str(path),
        "--sha256",
        digest,
        "--authorization",
        str(auth),
    ]
    result = subprocess.run(
        argv, capture_output=True, text=True, timeout=180, start_new_session=True
    )
    assert result.returncode == 0, result.stderr[-6000:]
    data = json.loads(result.stdout)
    assert data["completed"] and data["child_returncode"] == 0
    assert not data["automatic_retry"] and data["measurement"]["cpu_seconds_final"] >= 0
    completion = json.loads((path.parent / "execution/completion.json").read_text())
    assert completion["independent_restore"]["result"]["files_verified"] == 5
    tool = json.loads(Path(completion["tool_result"]["receipt"]).read_text())
    assert tool["result"]["recovery"]["reused_verified_copies"] == 5
    assert tool["verification"]["checkpoints"]["durable_completed_files"] == 5
    if independent_io:
        assert data["io_observation"]["sequence"] > 0
        assert data["independent_observer"]["failure"] is None
        assert (path.parent / "supervision/observer-events.jsonl").is_file()
        assert data["process_diagnostics"]
        journal = path.parent / "execution/payload-checkpoints/io-events.jsonl"
        events = [json.loads(line)["payload"] for line in journal.read_text().splitlines()]
        assert any(e.get("operation") == "Independent Restore" for e in events)
        assert (path.parent / "execution/final-stage-evidence.json").is_file()
        restored = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.run_wheel_payload_materialization",
                "--restore",
                str(path.parent / "execution"),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert restored.returncode == 0, restored.stderr
    repeated = subprocess.run(
        argv, capture_output=True, text=True, timeout=15, start_new_session=True
    )
    assert repeated.returncode != 0 and "NO_RESUME" in repeated.stderr


@pytest.mark.rootfs_observer_fixture
def test_supervisor_records_real_child_sigkill_without_retry_or_budget_reset(bundle, tmp_path):
    path, digest, auth = packet(bundle, tmp_path)
    argv = [
        sys.executable,
        "-m",
        "scripts.supervise_wheel_payload_materialization",
        "--review",
        str(path),
        "--sha256",
        digest,
        "--authorization",
        str(auth),
    ]
    with (
        (tmp_path / "supervisor.stdout").open("w") as out,
        (tmp_path / "supervisor.stderr").open("w") as err,
    ):
        p = subprocess.Popen(argv, stdout=out, stderr=err, start_new_session=True)
        try:
            marker = path.parent / "supervision/child.json"
            deadline = time.monotonic() + 20
            while not marker.exists() and p.poll() is None and time.monotonic() < deadline:
                time.sleep(0.005)
            assert marker.exists(), (tmp_path / "supervisor.stderr").read_text()
            child = json.loads(marker.read_text())["pid"]
            os.kill(child, signal.SIGSTOP)
            os.kill(child, signal.SIGKILL)
            code = p.wait(timeout=30)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
    assert code != 0
    evidence = json.loads((path.parent / "supervision/exit-evidence.json").read_text())
    assert evidence["child_returncode"] == -signal.SIGKILL
    assert evidence["kernel_termination_signal"] == signal.SIGKILL
    receipt = json.loads(Path(evidence["failure_receipt"]["path"]).read_text())
    assert receipt["status"] == "HALTED" and receipt["signal"] == signal.SIGKILL
    assert receipt["exit_code"] == -signal.SIGKILL
    assert not receipt["full_payload_integrity_verified"]
    assert not evidence["completed"] and not evidence["automatic_retry"]
    assert not Path(f"/proc/{child}").exists()
    retry = subprocess.run(argv, capture_output=True, text=True, timeout=15, start_new_session=True)
    assert retry.returncode != 0 and "NO_RESUME" in retry.stderr


def test_direct_worker_cannot_bypass_reviewed_supervisor(bundle, tmp_path):
    path, digest, auth = packet(bundle, tmp_path)
    with pytest.raises((ValueError, FileNotFoundError)):
        runner.execute(path, digest, json.loads(auth.read_text()))
    assert not (path.parent / "execution").exists()


def test_historical_source_descriptor_is_replanned_without_carrying_policy_approval(
    bundle, tmp_path
):
    old, plan, *_ = bundle
    materialize_wheel_runtime_payload(old, plan, authorize=lambda _: True, observe=lambda *_: None)
    plan["scanner_sha256"] = "0" * 64
    plan["plan_sha256"] = content_hash({k: v for k, v in plan.items() if k != "plan_sha256"})
    result = prep.prepare(
        tmp_path / "historical-policy-review",
        source_plan=plan,
        synthetic=True,
        resume_source=old,
        checkpoint_every=2,
    )
    packet = json.loads(
        (tmp_path / "historical-policy-review/review-final/payload-plan.json").read_text()
    )
    assert packet["scanner_sha256"] != "0" * 64 and result["exceptions_active"] is False
    assert plan["scanner_sha256"] == "0" * 64


def test_role_identity_does_not_require_io_permission_but_observer_default_still_does(monkeypatch):
    from adaptive_agent_harness.runtime.rootfs_observer import identity

    original = Path.read_text

    def deny_io(path, *args, **kwargs):
        if str(path) == f"/proc/{os.getpid()}/io":
            raise PermissionError("SYNTHETIC_PROC_IO_EXIT_RACE")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_io)
    role = identity(os.getpid(), include_io=False)
    assert role["pid"] == os.getpid() and role["uid"] == os.getuid() and role["io"] is None
    with pytest.raises(PermissionError, match="PROC_IO_EXIT_RACE"):
        identity(os.getpid())
