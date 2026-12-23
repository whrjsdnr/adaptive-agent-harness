"""Small repository-owned execution fixture, not a generated user Agent."""

import errno
import json
import os
import signal
import sys
import time
from pathlib import Path

mode = sys.argv[1]
if mode == "normal":
    payload = bytearray(4 * 1024**2)
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        sum(range(10000))
    print("ok", flush=True)
elif mode == "nonzero":
    sys.exit(7)
elif mode in ("timeout", "forced"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(60)
elif mode == "oom":
    payloads = []
    while True:
        payloads.append(bytearray(8 * 1024**2))
elif mode == "policy":
    assert os.getuid() == os.getgid() == 10001
    status = Path("/proc/self/status").read_text()
    assert "CapEff:\t0000000000000000" in status
    assert "NoNewPrivs:\t1" in status
    assert sorted(p.name for p in Path("/sys/class/net").iterdir()) == ["lo"]
    assert not Path("/var/run/docker.sock").exists()
    try:
        Path("/opt/agent/forbidden").write_text("forbidden")
    except OSError as exc:
        assert exc.errno in (errno.EROFS, errno.EACCES)
    else:
        raise AssertionError("root filesystem writable")
    quota, period = map(int, Path("/sys/fs/cgroup/cpu.max").read_text().split())
    assert quota / period == 1
    assert int(Path("/sys/fs/cgroup/memory.max").read_text()) == 128 * 1024**2
    assert int(Path("/sys/fs/cgroup/pids.max").read_text()) == 16
    print(json.dumps({"policy": "checked", "pid": os.getpid()}), flush=True)
else:
    raise ValueError("unsupported fixture mode")
