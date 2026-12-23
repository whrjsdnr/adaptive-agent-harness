"""Compare Linux exit evidence and a test-only ACK protocol, without ML or network."""

import hashlib
import json
import os
import select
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
import hashlib,json,mmap,os,resource,select,sys
resource.setrlimit(resource.RLIMIT_AS,(256*1024**2,256*1024**2))
resource.setrlimit(resource.RLIMIT_CPU,(3,3))
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
mode,gate,ready,ack,path,token=sys.argv[1:]
gate,ready,ack=map(int,(gate,ready,ack))
os.read(gate,1)
# Slow mm teardown exposes the actual PF_EXITING-before-zombie kernel interval.
maps=[mmap.mmap(-1,4096) for _ in range(40000)] if mode=='A-transition' else []
for p in maps:p[0]=1
result={'ids':['A','B','C'],'probabilities':[.2,.5,.3]}
with open(path,'x') as f:
 json.dump(result,f);f.flush();os.fsync(f.fileno())
os.chmod(path,0o600)
os.write(ready,b'1')
if mode.startswith('B'):
 if mode=='B-crash':os._exit(70)
 payload=b''
 while True:
  if not select.select([ack],[],[],1)[0]:os._exit(73)
  data=os.read(ack,513-len(payload))
  if not data:break
  payload+=data
  if len(payload)>512:os._exit(70)
 try:
  value=json.loads(payload)
  if value!={'token':token,'result_sha256':hashlib.sha256(open(path,'rb').read()).hexdigest()}:os._exit(70)
 except BaseException:os._exit(70)
else:
 os.read(ack,1)
os._exit(70 if mode=='A-crash' else 0)
"""


def case(mode, directory):
    gate_r, gate_w = os.pipe()
    ready_r, ready_w = os.pipe()
    ack_r, ack_w = os.pipe()
    guard = RssMemoryWatchdog(
        SimpleNamespace(
            ram_bytes=3 * 1024**3, memory_poll_seconds=0.05, reserve_headroom_bytes=1024**3
        )
    )
    guard.create()
    process = None
    record = {}
    ack_open = True
    try:
        token = os.urandom(16).hex()  # Synthetic protocol nonce, never a credential.
        result = directory / "result.json"
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                CHILD,
                mode,
                str(gate_r),
                str(ready_w),
                str(ack_r),
                str(result),
                token,
            ],
            env={},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            pass_fds=(gate_r, ready_w, ack_r),
            start_new_session=True,
        )
        guard.attach(process.pid)
        os.write(gate_w, b"1")
        if not select.select([ready_r], [], [], 3)[0] or os.read(ready_r, 1) != b"1":
            raise ValueError("FIXTURE_NOT_READY")
        guard.sample()
        content = result.read_bytes()
        parsed = json.loads(content)
        assert parsed == {"ids": ["A", "B", "C"], "probabilities": [0.2, 0.5, 0.3]}
        assert result.stat().st_mode & 0o777 == 0o600
        digest = hashlib.sha256(content).hexdigest()
        if mode in ("B-tamper", "A-tamper"):
            result.write_text("{}")
        if mode.startswith("B"):
            frame = json.dumps({"token": token, "result_sha256": digest}).encode()
            if mode == "B-forged":
                frame = json.dumps({"token": "wrong", "result_sha256": digest}).encode()
            if mode == "B-duplicate":
                frame += b"\n" + frame
            if mode not in ("B-no-ack", "B-crash"):
                os.write(ack_w, frame)
            if mode != "B-no-ack":
                os.close(ack_w)
                ack_open = False
        else:
            os.write(ack_w, b"1")
        if mode == "A-transition":
            guard.process = process
            end = time.monotonic() + 3
            missing_exiting = False
            while process.poll() is None and time.monotonic() < end:
                try:
                    fields = (
                        Path(f"/proc/{process.pid}/stat").read_text().rsplit(") ", 1)[1].split()
                    )
                    flags = int(fields[6])
                    status = Path(f"/proc/{process.pid}/status").read_text()
                    if flags & 4 and "VmRSS:" not in status:
                        missing_exiting = True
                        guard.sample()
                        if any(
                            v["state"] == "EXIT_TRANSITION_PENDING"
                            for v in guard.data["process_events"]
                        ):
                            break
                except FileNotFoundError:
                    pass
            record["kernel_missing_mm_with_pf_exiting_observed"] = missing_exiting
        outcome = guard.wait(process, 3)
        clean = cleanup_personal_process(process, guard, time.monotonic() + 5)
        accepted = (
            outcome.get("container_exit_code") == 0
            and clean
            and guard.data["monitoring_verified"]
            and hashlib.sha256(result.read_bytes()).hexdigest() == digest
        )
        assert accepted == (mode in ("A-normal", "A-transition", "B-normal"))
        assert clean and not guard.members()
        if mode == "B-no-ack":
            assert process.returncode == 73
        if mode in ("A-crash", "B-forged", "B-duplicate", "B-crash", "B-tamper"):
            assert process.returncode == 70
        record.update(
            status="PASS",
            accepted=accepted,
            result_status="ACCEPTED" if accepted else "QUARANTINED",
            exit_code=process.returncode,
            cleanup=True,
            observation=guard.observation(),
        )
        if mode == "A-transition":
            assert record["kernel_missing_mm_with_pf_exiting_observed"]
            assert any(
                v["state"] == "EXIT_TRANSITION_PENDING" for v in guard.data["process_events"]
            )
    finally:
        if process is not None:
            if process.poll() is None:
                assert cleanup_personal_process(process, guard, time.monotonic() + 5)
            process.wait(timeout=1)
        for fd in (gate_r, gate_w, ready_r, ready_w, ack_r):
            os.close(fd)
        if ack_open:
            os.close(ack_w)
    return record


def main():
    output = Path(sys.argv[1])
    assert not output.exists()
    records = {}
    try:
        for mode in (
            "A-normal",
            "A-transition",
            "A-crash",
            "A-tamper",
            "B-normal",
            "B-no-ack",
            "B-forged",
            "B-duplicate",
            "B-crash",
            "B-tamper",
        ):
            with tempfile.TemporaryDirectory(prefix="aah-acceptance-") as directory:
                records[mode] = case(mode, Path(directory))
        result = {
            "status": "PASS",
            "actual_kernel_cases": len(records),
            "cases": records,
            "model_loads": 0,
            "inferences": 0,
            "B_is_test_only": True,
            "A_transition_fixture_tight_observation": "Fixture-only kernel-window capture; production polling remains50ms.",
        }
    except BaseException as error:
        result = {"status": "FAILED", "completed": records, "error_type": type(error).__name__}
        raise
    finally:
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(result, f, indent=2)
    print(json.dumps({"status": "PASS", "actual_kernel_cases": len(records)}))


if __name__ == "__main__":
    main()
