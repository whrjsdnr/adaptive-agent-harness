"""Explicit tiny process-tree observation probe; no model, OOM, sudo or cgroup."""

import json
import os
import select
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).absolute().parents[2] / "src"))

from adaptive_agent_harness.advisor.personal_watchdog import RssMemoryWatchdog

CHILD = "import sys; x=bytearray(4*1024**2); print('R',flush=True); sys.stdin.buffer.read(1)"
ROOT = """
import subprocess, sys
x=bytearray(8*1024**2)
child=subprocess.Popen([sys.executable,'-I','-B','-S','-c',sys.argv[1]],
 stdin=subprocess.PIPE,stdout=subprocess.PIPE,start_new_session=True,env={'PATH':'/usr/bin:/bin'})
assert child.stdout.readline()==b'R\\n'
print('R',flush=True)
sys.stdin.buffer.read(1)
"""


def main():
    assert os.getuid() != 0
    guard = RssMemoryWatchdog(
        SimpleNamespace(
            ram_bytes=2147483648, reserve_headroom_bytes=1073741824, memory_poll_seconds=0.05
        )
    )
    guard.create()
    process = subprocess.Popen(
        [sys.executable, "-I", "-B", "-S", "-c", ROOT, CHILD],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    observed = 0
    try:
        guard.attach(process.pid)
        assert select.select([process.stdout], [], [], 5)[0], "FIXTURE_START_TIMEOUT"
        assert process.stdout.readline() == b"R\n"
        guard.sample()
        observed = len(guard.identities)
        assert observed == 2 and guard.data["peak_tree_rss_bytes"] >= 12 * 1024**2
    finally:
        try:
            guard.kill()
        finally:
            process.kill()
        process.wait(timeout=5)
        process.stdin.close()
        process.stdout.close()
        clean = guard.cleanup()
    assert clean
    remaining = guard.members()
    assert not any(not node["zombie"] for node in remaining.values())
    print(
        json.dumps(
            {
                "scope": "STDLIB_PROCESS_TREE_ONLY_NOT_LAYA",
                "status": "PASS",
                "observed_processes": observed,
                "leader_exit_code": process.returncode,
                "live_descendants_after": 0,
                "unreaped_zombies_observed": sum(n["zombie"] for n in remaining.values()),
                "cleanup_verified": clean,
                "memory": guard.observation(),
                "actual_model_loads": 0,
                "actual_model_inferences": 0,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
