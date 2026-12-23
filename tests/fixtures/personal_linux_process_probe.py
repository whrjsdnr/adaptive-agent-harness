"""Explicit model-free Linux kernel probe; never imported by the unit test suite.

Invoke with project Python and an absent output JSON path. Only tiny private
subprocesses are created. No ML imports, network, cgroups or system changes.
"""

import hashlib
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from adaptive_agent_harness.advisor.personal_watchdog import RssMemoryWatchdog  # noqa: E402

CHILD = r"""
import ctypes,json,os,resource,signal,sys,threading,time
resource.setrlimit(resource.RLIMIT_AS,(256*1024**2,256*1024**2))
resource.setrlimit(resource.RLIMIT_CPU,(2,2))
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
mode,gate,finish,ready,path=sys.argv[1:]
gate,finish,ready=map(int,(gate,finish,ready))
os.read(gate,1)
if mode in ('leader','leader-kill'):
    def alive():
        allocation=bytearray(8*1024**2)
        os.write(ready,b'1')
        os.read(finish,1)
        os._exit(0)
    threading.Thread(target=alive).start()
    ctypes.CDLL(None).pthread_exit(None)
elif mode=='threshold':
    allocation=bytearray(8*1024**2)
    os.write(ready,b'1');os.read(finish,1)
elif mode=='descendant':
    child=os.fork()
    if child==0:
        time.sleep(2);os._exit(0)
    os.write(ready,b'1');os.read(finish,1)
    os.kill(child,signal.SIGKILL);os.waitpid(child,0)
elif mode in ('result','tampered'):
    with open(path,'x') as f:json.dump({'candidate_ids':['A','B','C'],'probabilities':[.2,.5,.3]},f)
    os.chmod(path,0o600)
    os.write(ready,b'1');os.read(finish,1)
else:
    os.write(ready,b'1');os.read(finish,1)
"""


def probe(mode, directory):
    gate_r, gate_w = os.pipe()
    finish_r, finish_w = os.pipe()
    ready_r, ready_w = os.pipe()
    guard = RssMemoryWatchdog(
        SimpleNamespace(
            ram_bytes=3 * 1024**3,
            memory_poll_seconds=0.05,
            reserve_headroom_bytes=1024**3,
        )
    )
    guard.create()
    process = None
    report = {}
    try:
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                CHILD,
                mode,
                str(gate_r),
                str(finish_r),
                str(ready_w),
                str(directory / "result.json"),
            ],
            env={},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            pass_fds=(gate_r, finish_r, ready_w),
            start_new_session=True,
        )
        guard.attach(process.pid)
        os.write(gate_w, b"1")
        if not select.select([ready_r], [], [], 2)[0] or os.read(ready_r, 1) != b"1":
            raise ValueError("FIXTURE_NOT_READY")
        if mode.startswith("leader"):
            end = time.monotonic() + 1
            while time.monotonic() < end:
                guard.sample()
                if any(
                    e["state"] == "LEADER_ZOMBIE_THREADS_ALIVE"
                    for e in guard.data["process_events"]
                ):
                    break
                time.sleep(0.005)
            else:
                raise ValueError("LEADER_ZOMBIE_NOT_OBSERVED")
            event = next(
                e
                for e in guard.data["process_events"]
                if e["state"] == "LEADER_ZOMBIE_THREADS_ALIVE"
            )
            assert event["memory_tid"] != process.pid and event["tgid"] == process.pid
            assert event["rss_present"] and event["swap_present"] and not event["pidfd_exited"]
            assert process.poll() is None
            # One mm sample, not one charge per thread. Independent task status.
            tid = event["memory_tid"]
            values = dict(
                line.split(":", 1)
                for line in Path(f"/proc/{process.pid}/task/{tid}/status").read_text().splitlines()
            )
            expected = int(values["VmRSS"].split()[0]) * 1024
            assert 8 * 1024**2 <= guard.data["peak_tree_rss_bytes"] <= expected + 1024**2
        if mode == "threshold":
            guard.plan.ram_bytes = 4 * 1024**2  # Fixture-only low threshold, not a Laya plan.
            guard.sample()
            assert guard.data["termination_reason"] == "RSS_THRESHOLD_EXCEEDED"
        elif mode == "descendant":
            guard.sample()
            assert len(guard.identities) >= 2
        elif mode in ("result", "tampered"):
            data = (directory / "result.json").read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if mode == "tampered":
                (directory / "result.json").write_text("{}")
            report["result_hash_valid"] = (
                hashlib.sha256((directory / "result.json").read_bytes()).hexdigest() == digest
            )
            assert report["result_hash_valid"] == (mode == "result")
        if mode in ("leader-kill", "sigkill", "threshold"):
            guard.kill()
            process.wait(timeout=1)
            report["worker_exit_code"] = process.returncode
            assert process.returncode == -signal.SIGKILL
        elif mode == "timeout":
            result = guard.wait(process, 0.1)
            assert result == {"timeout": True}
            guard.kill()
            process.wait(timeout=1)
            report["timeout"] = True
        else:
            os.write(finish_w, b"1")
            result = guard.wait(process, 2)
            assert result == {"container_exit_code": 0}
            assert guard.data["monitoring_verified"]
        report.update(
            status="PASS", observation=guard.observation(), worker_exit_code=process.returncode
        )
    finally:
        if process is not None:
            if process.poll() is None:
                guard.kill()
                process.wait(timeout=1)
            report["cleanup_verified"] = guard.cleanup(deadline=time.monotonic() + 1)
            assert report["cleanup_verified"]
            assert not any(
                not guard.exited_identity(pid, start) for pid, start in guard.identities.items()
            )
            process.stderr.close()
        for fd in (gate_r, gate_w, finish_r, finish_w, ready_r, ready_w):
            os.close(fd)
    return report


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Require absent output JSON path")
    output = Path(sys.argv[1])
    if output.exists():
        raise SystemExit("Output conflict")
    cases = {}
    for mode in (
        "normal",
        "leader",
        "leader-kill",
        "threshold",
        "timeout",
        "sigkill",
        "descendant",
        "result",
        "tampered",
    ):
        with tempfile.TemporaryDirectory(prefix="aah-linux-fixture-") as directory:
            cases[mode] = probe(mode, Path(directory))
    data = (
        json.dumps(
            {
                "status": "PASS",
                "actual_kernel_cases": len(cases),
                "cases": cases,
                "model_loads": 0,
                "inferences": 0,
            },
            indent=2,
        ).encode()
        + b"\n"
    )
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    print(
        json.dumps(
            {
                "status": "PASS",
                "actual_kernel_cases": len(cases),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    )


if __name__ == "__main__":
    main()
