"""Offline synthetic data only; never consume a real ARM64 materialization budget."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from scripts import prepare_arm64_materialization_review as prepare
from scripts import run_arm64_materialization as runner
from tests.unit.test_arm64_materialization_review import fixture_review

from adaptive_agent_harness.contracts.wheel_policy import CredentialContentApproval
from adaptive_agent_harness.porting.rootfs_io import RootfsIO, TimedAudit, correlate_io
from adaptive_agent_harness.runtime import rootfs_observer as observer


def synthetic_review(tmp_path):
    patches = pytest.MonkeyPatch()
    try:
        path, _, _ = fixture_review.__wrapped__(tmp_path, patches)
    finally:
        patches.undo()
    original = json.loads(path.read_text())
    result = prepare.create_review(
        tmp_path / "independent",
        json.loads((path.parent / "materialization-plan.json").read_text()),
        json.loads((path.parent / "pydantic-content-review.pending.json").read_text()),
        json.loads((path.parent / "mount-contract.pending.json").read_text()),
        original["scope"]["static_trust"],
        {},
        {"synthetic_fixture_only": True},
        independent_observer=True,
    )
    new = tmp_path / "independent/execution-approval-request.json"
    r = json.loads(new.read_text())
    credential = CredentialContentApproval(
        approved_by="OFFLINE_SYNTHETIC_ONLY",
        decision="APPROVE",
        expires_at=r["scope"]["expires_at"],
        review_sha256=json.loads((new.parent / "pydantic-content-review.pending.json").read_text())[
            "review_sha256"
        ],
        environment_sha256=r["scope"]["environment_sha256"],
        risk_acknowledgement="Synthetic bytes, not real ARM64 authorization",
    )
    a = {
        "grants": [
            dict(
                g,
                status="APPROVED",
                approved_by="OFFLINE_SYNTHETIC_ONLY",
                review_sha256=result["review_sha256"],
            )
            for g in r["approvals"]
        ],
        "credential_approval": credential.model_dump(mode="json"),
    }
    (new.parent / "authorization.json").write_text(json.dumps(a))
    return new, result["review_sha256"]


DRIVER = r"""
import json,os,sys,time
from pathlib import Path
from scripts import run_arm64_materialization as runner
from adaptive_agent_harness.porting import arm64_materialization as materializer
path=Path(sys.argv[1]); sha=sys.argv[2]; mode=sys.argv[3]
a=json.loads((path.parent/'authorization.json').read_text()); original=os.fsync; delayed=False
captured=None
if mode=='observer_fault':
    original_observer=runner.PrestartedObserver
    class CapturingObserver(original_observer):
        def __init__(self,*a,**kw):
            global captured
            super().__init__(*a,**kw)
            captured=self
    runner.PrestartedObserver=CapturingObserver

def delay(fd):
    global delayed
    target=os.readlink('/proc/self/fd/'+str(fd))
    audit_sync=(mode=='audit' and target.endswith('/execution')
                and sys._getframe(1).f_code.co_name=='<lambda>')
    file_sync=(mode!='audit' and target.endswith('/rootfs/usr/file'))
    if (audit_sync or file_sync) and not delayed:
        delayed=True
        pf=json.loads((path.parent/'execution/process-preflight.json').read_text())
        (path.parent/'pause-ready.json').write_text(json.dumps(pf))
        if mode=='observer_fault':
            os.write(captured.control_write,b'X')
        time.sleep(6.2 if mode=='audit' else 4.2)
    return original(fd)
if mode in ('fsync','pause','kill','audit','observer_fault'):
    materializer.os.fsync=delay
try:
    result=runner.execute(path,sha,a)
    print(json.dumps(result))
except BaseException as error:
    print(str(error),file=sys.stderr)
    raise
"""


@pytest.mark.parametrize("mode", ["fsync", "pause", "kill", "audit", "observer_fault"])
@pytest.mark.rootfs_observer_fixture
def test_real_three_process_offline_lifecycle(tmp_path, mode):
    path, digest = synthetic_review(tmp_path)
    with (
        (tmp_path / "driver.stdout").open("wb") as out,
        (tmp_path / "driver.stderr").open("wb") as err,
    ):
        process = subprocess.Popen(
            [sys.executable, "-c", DRIVER, str(path), digest, mode],
            cwd=Path.cwd(),
            env={**os.environ, "AAH_ROOTFS_REVIEW_SHA256": digest},
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        ready = path.parent / "pause-ready.json"
        deadline = time.monotonic() + 20
        try:
            while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            assert ready.exists(), (tmp_path / "driver.stderr").read_text()
            ack = json.loads(ready.read_text())
            identities = [process.pid, ack["restorer"]["pid"], ack["observer"]["identity"]["pid"]]
            assert len(set(identities)) == 3
            assert ack["limits"]["observed"]["real_uid_task_limit"] == 128
            assert ack["observer"]["limits"]["observed"]["real_uid_task_limit"] == 128
            assert ack["restorer"]["limits"]["observed"]["real_uid_task_limit"] == 128
            if mode == "pause":
                os.kill(process.pid, signal.SIGSTOP)
                time.sleep(3.4)
                os.kill(process.pid, signal.SIGCONT)
            elif mode == "kill":
                os.kill(ack["observer"]["identity"]["pid"], signal.SIGKILL)
            code = process.wait(timeout=30)
        finally:
            if process.poll() is None:
                os.kill(process.pid, signal.SIGCONT)
                process.kill()
                process.wait(timeout=5)
    execution = path.parent / "execution"
    if mode in {"kill", "audit", "observer_fault"}:
        assert code != 0
        failure = json.loads(next(execution.glob("*.receipt.json")).read_text())
        assert (
            failure["code"]
            == {
                "kill": "ROOTFS_OBSERVER_EXIT",
                "audit": "AUDIT_WAL_LIMIT_OR_INITIALIZATION_DEADLINE",
                "observer_fault": "ROOTFS_TERMINATED",
            }[mode]
        )
        assert failure["audit_failure_committed"]
        assert not (execution / "completion.json").exists()
        observed = json.loads((execution / "failure-observer.json").read_text())
        if mode == "kill":
            assert observed["process_returncode"] == -signal.SIGKILL
        elif mode == "observer_fault":
            assert any(
                row["payload"]["kind"] == "FAILURE"
                and row["payload"]["reason"] == "ROOTFS_OBSERVER_CONTROL"
                for row in observed["records"]
            )
            assert failure["audit_checkpoint"]["verified"]
        else:
            assert observed["failure"] is None and observed["samples"] >= 12
            summary = json.loads((execution / "final-io-summary.json").read_text())
            assert summary["operations"]["Audit Commit"]["max_seconds"] >= 6
            correlation = correlate_io(execution / "io-events.jsonl", digest, observed["records"])
            assert any(
                row["operation"] == "Audit Commit"
                and row["independent_samples_during_operation"] >= 12
                and row["maximum_unsampled_segment_seconds"] <= 3
                for row in correlation["long_operations"]
            )
            (path.parent / "correlation.json").write_text(json.dumps(correlation, indent=2))
    else:
        assert code == 0, (tmp_path / "driver.stderr").read_text()
        restored = runner.restore(execution)
        assert restored["verified"] and restored["audit"]["events"] == 2
        samples = json.loads((execution / "observer-final.json").read_text())
        assert samples["closed"] and samples["cleanup"]["cleanup_verified"]
        prefix = json.loads((execution / "observer-samples.json").read_text())
        samples["records"] = prefix["records"] + samples["records_after_snapshot"]
        records = [r["payload"] for r in samples["records"] if r["payload"]["kind"] == "SAMPLE"]
        gaps = [b["monotonic"] - a["monotonic"] for a, b in zip(records, records[1:], strict=False)]
        assert len(records) >= 8 and max(gaps) <= 3
        summary = json.loads((execution / "io-summary.json").read_text())
        assert (
            summary["operations"]["Audit Commit" if mode == "audit" else "fsync"]["max_seconds"]
            >= 4
        )
        correlation = correlate_io(execution / "io-events.jsonl", digest, samples["records"])
        assert not correlation["rootfs_progress_or_integrity_verified"]
        assert any(
            row["independent_samples_during_operation"] >= 6
            and row["maximum_unsampled_segment_seconds"] <= 3
            for row in correlation["long_operations"]
        )
        (path.parent / "correlation.json").write_text(json.dumps(correlation, indent=2))
        assert {
            "File Write",
            "Directory Sync",
            "SHA-256",
            "Manifest Update",
            "Audit Commit",
            "Checkpoint",
            "Archive Read",
            "Decompression",
        }.issubset(summary["operations"])
        if mode == "pause":
            assert any(t["state"] == "T" for row in records for t in row["targets"])
    assert all(not Path(f"/proc/{pid}").exists() for pid in identities)


def test_hash_chained_io_error_and_audit_latency(tmp_path):
    with tempfile.TemporaryFile() as file:
        ticks = iter([1.0, 5.2, 6.0, 10.5])
        trace = RootfsIO(file.fileno(), seed="a" * 64, clock=lambda: next(ticks))
        with trace.span("fsync", "fixture"):
            pass

        def fail(rows):
            raise ValueError("AUDIT_FIXTURE_FAILURE")

        with pytest.raises(ValueError, match="AUDIT_FIXTURE_FAILURE"):
            TimedAudit(fail, trace)([])
        result = trace.summary()
        assert result["operations"]["fsync"]["p95_seconds"] == 4.2
        assert result["operations"]["Audit Commit"]["failed"] == 1
        assert result["operations"]["Audit Commit"]["max_seconds"] == 4.5
        file.seek(0)
        rows = [json.loads(line) for line in file]
        assert len(rows) == 4 and rows[-1]["payload"]["status"] == "ERROR"


@pytest.mark.parametrize("attack", ["gap", "identity", "chain", "sequence", "future"])
def test_observer_channel_fails_closed(tmp_path, attack, monkeypatch):
    # Protocol test uses a real host sample, but no process or materialization is started.
    current = (
        observer.LinuxBuildHostSampler((tmp_path,), observe_oom=True)
        .sample()
        .model_dump(mode="json")
    )
    me = observer.identity(os.getpid())
    client = observer.PrestartedObserver.__new__(observer.PrestartedObserver)
    client.journal = tempfile.TemporaryFile()
    client.err = tempfile.TemporaryFile()
    client.offset, client.buffer, client.head = 0, b"", "a" * 64
    client.records, client.samples = [], []
    client.ready = {"identity": me}
    client.last = current["monotonic_seconds"] - (4 if attack == "gap" else 0.1)
    client.final_seen = client.closing = False
    if attack == "identity":
        current["observer_starttime"] += 1
    if attack == "future":
        current["monotonic_seconds"] += 30
    data = {
        "kind": "SAMPLE",
        "host": current,
        "identity": me,
        "targets": [],
        "monotonic": current["monotonic_seconds"],
    }
    row = observer.packet(2 if attack == "sequence" else 1, "a" * 64, data)
    if attack == "chain":
        row["sha256"] = "f" * 64
    client.journal.write((json.dumps(row) + "\n").encode())
    client.journal.flush()
    try:
        with pytest.raises(ValueError):
            client.consume()
    finally:
        client.journal.close()
        client.err.close()


@pytest.mark.parametrize(
    "violation",
    ["psi", "oom", "gap", "restorer_dead", "oom_handoff", "swap_handoff", "parent_stopped"],
)
def test_independent_worker_protects_owned_parent_only(tmp_path, monkeypatch, violation):
    from adaptive_agent_harness.contracts.buildkit_watchdog import (
        BridgeDirectABIWatchdogPolicy,
        BuildHostSample,
    )

    now = time.monotonic()
    restorer_pid = os.getpid() + 10000000

    def ident(pid):
        if violation == "restorer_dead" and pid == restorer_pid and emitted_ready:
            raise FileNotFoundError("fixture exited")
        return {
            "pid": pid,
            "starttime": 1,
            "uid": os.getuid(),
            "state": "T" if violation == "parent_stopped" and pid == os.getppid() else "S",
        }

    emitted_ready = False
    baseline = BuildHostSample(
        monotonic_seconds=now,
        available_bytes=8 * 1024**3,
        swap_used_bytes=0,
        memory_some_avg10=0,
        memory_full_avg10=0,
        cpu_some_avg10=0,
        cpu_full_avg10=0,
        cpu_busy_percent=1,
        disk_free_bytes={str(tmp_path): 100 * 1024**3},
        disk_io_sectors={},
        observer_pid=os.getpid(),
        observer_starttime=1,
        oom_kill_count=0,
    )
    updates = {"monotonic_seconds": now + 0.01}
    if violation in {"psi", "parent_stopped"}:
        updates["memory_full_avg10"] = 11
    if violation == "oom":
        updates["oom_kill_count"] = 1
    if violation == "gap":
        updates["monotonic_seconds"] = now + 4
    own = baseline
    if violation == "oom_handoff":
        own = baseline.model_copy(update={"oom_kill_count": 1})
        updates["oom_kill_count"] = 1
    if violation == "swap_handoff":
        own = baseline.model_copy(update={"swap_used_bytes": 1024**3})
        updates["swap_used_bytes"] = 1024**3
    samples = iter([own, baseline.model_copy(update=updates)])

    class Sampler:
        def __init__(self, *args, **kwargs):
            pass

        def sample(self):
            return next(samples)

    original_emit = observer.Journal.emit

    def emit(self, payload):
        nonlocal emitted_ready
        original_emit(self, payload)
        if payload["kind"] == "READY":
            emitted_ready = True

    signals = []
    with tempfile.TemporaryFile() as journal, tempfile.TemporaryFile() as control:
        monkeypatch.setenv("AAH_ROOTFS_OBSERVER_FD", str(journal.fileno()))
        monkeypatch.setenv("AAH_ROOTFS_OBSERVER_CONTROL_FD", str(control.fileno()))
        monkeypatch.setenv("AAH_ROOTFS_RESTORER_PID", str(restorer_pid))
        monkeypatch.setenv("AAH_ROOTFS_OBSERVER_DEADLINE", str(time.monotonic() + 30))
        monkeypatch.setenv(
            "AAH_ROOTFS_PREFLIGHT_BASELINE",
            baseline.model_copy(update={"observer_pid": os.getppid()}).model_dump_json(),
        )
        monkeypatch.setattr(observer, "identity", ident)
        monkeypatch.setattr(observer, "LinuxBuildHostSampler", Sampler)
        monkeypatch.setattr(observer.Journal, "emit", emit)
        monkeypatch.setattr(observer.select, "select", lambda *a: ([], [], []))
        monkeypatch.setattr(observer.os, "pidfd_open", lambda pid: os.dup(journal.fileno()))
        monkeypatch.setattr(
            observer.signal, "pidfd_send_signal", lambda fd, sig: signals.append(sig)
        )
        policy = BridgeDirectABIWatchdogPolicy().model_dump(mode="json")
        with pytest.raises((ValueError, FileNotFoundError)):
            observer.observer_worker(
                tmp_path,
                {"resources": {}, "host_policy": policy, "maximum_seconds": 30},
                "a" * 64,
                lambda config: {"observed": config},
            )
        journal.seek(0)
        rows = [json.loads(line) for line in journal]
        assert [r["payload"]["kind"] for r in rows] == ["READY", "FAILURE"]
        assert signals == (
            [signal.SIGTERM, signal.SIGCONT] if violation == "parent_stopped" else [signal.SIGTERM]
        )


def test_actual_heartbeat_loss_is_not_a_warning(tmp_path):
    client = observer.PrestartedObserver.__new__(observer.PrestartedObserver)
    client.failure = None
    client.consume = lambda: None
    client.process = type("Process", (), {"poll": lambda self: None})()
    client.last = time.monotonic() - 3.1
    with pytest.raises(ValueError, match="HEARTBEAT_GAP"):
        client.check()


def test_pressure_failure_snapshot_remains_terminal():
    client = observer.PrestartedObserver.__new__(observer.PrestartedObserver)
    client.failure = "ROOTFS_OBSERVER_SAMPLE_GAP"
    with pytest.raises(ValueError, match="SAMPLE_GAP"):
        client.check()
    with pytest.raises(ValueError, match="SAMPLE_GAP"):
        client.finish()


def test_unconfirmed_observer_cleanup_never_becomes_success(monkeypatch):
    client = observer.PrestartedObserver.__new__(observer.PrestartedObserver)
    client.failure = None
    client.process = object()
    client.control_read, client.control_write = os.pipe()
    client.consume = lambda: None
    client.final_seen = True
    client.buffer = b""
    monkeypatch.setattr(
        observer,
        "observe_owned_process",
        lambda *a, **kw: {"cleanup_verified": False, "returncode": 0},
    )
    try:
        with pytest.raises(ValueError, match="CLEANUP"):
            client.finish()
    finally:
        os.close(client.control_read)
        os.close(client.control_write)
