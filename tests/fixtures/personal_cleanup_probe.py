"""Explicit tiny Linux cleanup fixtures; no models, network or host configuration."""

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
from adaptive_agent_harness.advisor.personal_worker import cleanup_personal_process  # noqa: E402

CHILD = r"""
import ctypes,json,os,resource,signal,sys,threading
resource.setrlimit(resource.RLIMIT_AS,(256*1024**2,256*1024**2))
resource.setrlimit(resource.RLIMIT_CPU,(2,2))
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
mode,gate,finish,ready,path=sys.argv[1:]
gate,finish,ready=map(int,(gate,finish,ready))
os.read(gate,1)
if mode=='leader':
 def live():
  allocation=bytearray(8*1024**2)
  os.write(ready,b'1');os.read(finish,1);os._exit(0)
 threading.Thread(target=live).start()
 ctypes.CDLL(None).pthread_exit(None)
else:
 if mode in ('ignore','timeout','memory'):
  signal.signal(signal.SIGTERM,signal.SIG_IGN)
 if mode=='descendant':
  child_ready_r,child_ready_w=os.pipe()
  child=os.fork()
  if child==0:
   signal.signal(signal.SIGTERM,signal.SIG_IGN)
   os.write(child_ready_w,b'1');os.read(finish,1);os._exit(0)
  os.read(child_ready_r,1)
  def stop(sig,frame):
   os.waitpid(child,0)
   raise SystemExit(0)
  signal.signal(signal.SIGTERM,stop)
 allocation=bytearray(8*1024**2)
 if mode=='result':
  with open(path,'x') as f:json.dump({'ids':['A','B','C'],'scores':[.2,.5,.3]},f)
  os.chmod(path,0o600)
 os.write(ready,b'1');os.read(finish,1)
"""


class Process(subprocess.Popen):
    wait_calls = 0
    fail_wait = False

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self.fail_wait:
            raise ChildProcessError("injected wait failure on an already exited fixture")
        return super().wait(timeout=timeout)


def run_case(mode, directory):
    gate_r, gate_w = os.pipe()
    finish_r, finish_w = os.pipe()
    ready_r, ready_w = os.pipe()
    guard = RssMemoryWatchdog(
        SimpleNamespace(
            ram_bytes=3 * 1024**3, memory_poll_seconds=0.05, reserve_headroom_bytes=1024**3
        )
    )
    guard.create()
    process = None
    evidence = {}
    try:
        process = Process(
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
            stderr=subprocess.DEVNULL,
            pass_fds=(gate_r, finish_r, ready_w),
            start_new_session=True,
        )
        guard.attach(process.pid)
        os.write(gate_w, b"1")
        if not select.select([ready_r], [], [], 2)[0] or os.read(ready_r, 1) != b"1":
            raise ValueError("FIXTURE_NOT_READY")
        if mode == "leader":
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
                raise ValueError("ZOMBIE_LEADER_NOT_OBSERVED")
            assert process.poll() is None
            assert "cleanup" not in guard.data  # Observing a zombie leader does not signal it.
        if mode == "descendant":
            guard.sample()
            assert len(guard.identities) == 2
        if mode == "timeout":
            assert guard.wait(process, 0.1) == {"timeout": True}
        if mode == "memory":
            guard.plan.ram_bytes = (
                4 * 1024**2
            )  # Low fixture-only threshold, not a Laya policy change.
            guard.sample()
            assert guard.wait(process, 1) == {"memory_threshold_exceeded": True}
        if mode in ("normal", "leader", "already-exited", "duplicate", "wait-failure", "result"):
            if mode == "result":
                saved = (directory / "result.json").read_bytes()
                assert json.loads(saved)["ids"] == ["A", "B", "C"]
            os.write(finish_w, b"1")
            assert guard.wait(process, 2) == {"container_exit_code": 0}
        if mode == "wait-failure":
            process.fail_wait = True
        clean = cleanup_personal_process(process, guard, time.monotonic() + 5)
        assert clean == (mode != "wait-failure")
        record = guard.data["cleanup"]
        assert record["wait_called"]
        if mode in ("normal", "leader", "already-exited", "duplicate", "result"):
            assert record["term_signals"] == record["kill_signals"] == 0
            assert process.returncode == 0 and record["owned_child_reaped"]
        if mode == "term":
            assert process.returncode == -signal.SIGTERM
            assert record["term_signals"] == 1 and record["kill_signals"] == 0
        if mode in ("ignore", "timeout", "memory"):
            assert process.returncode == -signal.SIGKILL
            assert record["term_signals"] == 1 and record["kill_signals"] == 1
        if mode == "descendant":
            assert record["term_signals"] == 2 and record["kill_signals"] == 1
            assert process.returncode == 0 and len(guard.members()) == 0
        if mode == "wait-failure":
            assert record["status"] == "FAILED" and record["failure_code"] == "WAIT_FAILED"
        if mode in ("duplicate", "wait-failure"):
            before = (process.wait_calls, record["term_signals"], record["kill_signals"])
            assert cleanup_personal_process(process, guard, time.monotonic() + 5) == clean
            assert (process.wait_calls, record["term_signals"], record["kill_signals"]) == before
        if mode == "result":
            assert (directory / "result.json").read_bytes() == saved
        assert not guard.members()
        # No residual direct-child Zombie: the kernel wait status is already consumed.
        try:
            os.waitpid(process.pid, os.WNOHANG)
        except ChildProcessError:
            evidence["kernel_reaped"] = True
        else:
            raise ValueError("DIRECT_CHILD_NOT_REAPED")
        evidence.update(
            status="PASS",
            expected_cleanup=clean,
            worker_exit_code=process.returncode,
            wait_calls=process.wait_calls,
            observation=guard.observation(),
            processes_remaining=0,
        )
    finally:
        if process is not None:
            process.fail_wait = False
            if process.poll() is None:
                # Safety cleanup only; this never reruns a fixture or model.
                fresh = RssMemoryWatchdog(guard.plan)
                fresh.root_pid = guard.root_pid
                fresh.identities = dict(guard.identities)
                assert cleanup_personal_process(process, fresh, time.monotonic() + 5)
            process.wait(timeout=1)
        for fd in (gate_r, gate_w, finish_r, finish_w, ready_r, ready_w):
            os.close(fd)
    return evidence


def main():
    output = Path(sys.argv[1])
    if output.exists():
        raise SystemExit("Output exists; no overwrite")
    results = {}
    try:
        for mode in (
            "normal",
            "leader",
            "term",
            "ignore",
            "descendant",
            "timeout",
            "memory",
            "already-exited",
            "duplicate",
            "wait-failure",
            "result",
        ):
            with tempfile.TemporaryDirectory(prefix="aah-cleanup-fixture-") as directory:
                results[mode] = run_case(mode, Path(directory))
        report = {
            "status": "PASS",
            "actual_kernel_cases": len(results),
            "cases": results,
            "model_loads": 0,
            "inferences": 0,
            "injected_api_failure_cases": ["wait-failure"],
            "pid_reuse_and_permissions": "UNIT_MOCK_ONLY",
        }
    except Exception as error:
        report = {
            "status": "FAILED",
            "completed_cases": results,
            "failure_type": type(error).__name__,
        }
        raise
    finally:
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(report, f, indent=2)
    print(json.dumps({"status": "PASS", "actual_kernel_cases": len(results)}))


if __name__ == "__main__":
    main()
