"""Fixed synthetic guest probe/measurement entry. No import-time work."""

import errno
import hashlib
import json
import os
import resource
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path


def read(name):
    return Path(name).read_text().strip()


def denied(path):
    try:
        with open(path, "wb") as stream:
            stream.write(b"probe")
        return False
    except OSError as exc:
        return exc.errno in (errno.EROFS, errno.EPERM, errno.EACCES)


def main():
    mode, workers = sys.argv[1], int(sys.argv[2])
    if mode not in ("run", "crash", "timeout", "oom", "oom-init") or workers not in (1, 2, 4):
        raise ValueError("GUEST_INPUT_INVALID")
    expected_ram = 64 * 1024**2 if mode in ("oom", "oom-init") else 1024**3
    status = dict(line.split(":", 1) for line in read("/proc/self/status").splitlines())
    quota, period = read("/sys/fs/cgroup/cpu.max").split()
    checks = {
        "nonroot": os.getuid() == 65532 and os.getgid() == 65532,
        "no_capabilities": int(status["CapEff"], 16) == 0,
        "no_new_privileges": int(status["NoNewPrivs"]) == 1,
        "cpu_affinity": sorted(os.sched_getaffinity(0)) == [0, 1, 2, 3],
        "cpu_quota": quota != "max" and int(quota) / int(period) == 4,
        "memory_max": int(read("/sys/fs/cgroup/memory.max")) == expected_ram,
        "swap_max": read("/sys/fs/cgroup/memory.swap.max") == "0",
        "pids_max": read("/sys/fs/cgroup/pids.max") == "16",
        "readonly_root": denied("/aah-forbidden"),
        "readonly_agent": denied("/opt/agent/aah-forbidden"),
        "network_interfaces": sorted(p.name for p in Path("/sys/class/net").iterdir()) == ["lo"],
    }
    with socket.socket() as channel:
        channel.settimeout(1)
        try:
            channel.connect(("192.0.2.1", 9))
            checks["network_denied"] = False
        except OSError as exc:
            checks["network_denied"] = exc.errno in (errno.ENETUNREACH, errno.EACCES, errno.EPERM)
    Path("/work/probe").write_bytes(b"probe")
    Path("/work/probe").unlink()
    checks["work_writable"] = True
    mounts = read("/proc/self/mountinfo").splitlines()
    scratch = [line for line in mounts if line.split()[4] == "/work"]
    checks["work_tmpfs"] = (
        len(scratch) == 1
        and " - tmpfs " in scratch[0]
        and all(v in scratch[0].split()[5].split(",") for v in ("nosuid", "nodev", "noexec"))
    )
    checks["work_size"] = os.statvfs("/work").f_blocks * os.statvfs("/work").f_frsize == 8 * 1024**2
    if not all(checks.values()):
        print(json.dumps({"probe": checks, "error": "GUEST_POLICY_MISMATCH"}), flush=True)
        return 70
    if mode == "crash":
        return 7
    if mode in ("timeout", "oom-init"):
        print(json.dumps({"probe": checks, "mode": mode, "ready": True}), flush=True)
    if mode == "oom-init":
        # Deliberately bounded allocation inside the verified 64MiB cgroup.
        allocations = [bytearray(1024 * 1024) for _ in range(96)]
        return 72 if allocations else 73
    if mode == "timeout":
        time.sleep(60)
        return 71
    peaks = [0, 0]
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            rss = swap = 0
            for directory in Path("/proc").iterdir():
                if directory.name.isdecimal():
                    try:
                        fields = dict(
                            line.split(":", 1)
                            for line in (directory / "status").read_text().splitlines()
                        )
                        rss += int(fields.get("VmRSS", "0 kB").split()[0]) * 1024
                        swap += int(fields.get("VmSwap", "0 kB").split()[0]) * 1024
                    except (OSError, ValueError):
                        pass  # Exited tasks only affect a labelled sampled metric, not a safety grant.
            peaks[0] = max(peaks[0], rss + swap)
            peaks[1] = max(peaks[1], swap)
            stop.wait(0.05)

    sampler = threading.Thread(target=sample)
    sampler.start()
    command = [
        sys.executable,
        "-I",
        "-S",
        "-B",
        "/opt/agent/app.py",
        "--workers",
        str(workers),
        "--rounds",
        "1000",
    ]
    if mode == "oom":
        command = [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            "import time; a=[bytearray(1024*1024) for _ in range(96)]; time.sleep(1)",
        ]
    started = time.monotonic()
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=25)
    finally:
        elapsed = time.monotonic() - started
        stop.set()
        sampler.join(timeout=1)
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    events = dict(row.split() for row in read("/sys/fs/cgroup/memory.events").splitlines())
    raw = (
        Path("worker-observations.json").read_bytes()
        if mode == "run" and result.returncode == 0
        else None
    )
    report = {
        "probe": checks,
        "mode": mode,
        "workers": workers,
        "python_version": sys.version.split()[0],
        "agent_exit_code": result.returncode,
        "agent_wall_seconds": elapsed,
        "cpu_seconds": usage.ru_utime + usage.ru_stime,
        "sampled_tree_peak_rss_swap_bytes": peaks[0],
        "sampled_swap_peak_bytes": peaks[1],
        "kernel_memory_peak_charged_bytes": int(read("/sys/fs/cgroup/memory.peak")),
        "memory_events": {k: int(v) for k, v in events.items()},
        "stdout": json.loads(result.stdout) if mode == "run" and result.returncode == 0 else None,
        "observations": json.loads(raw) if raw else None,
        "observations_sha256": hashlib.sha256(raw).hexdigest() if raw else None,
    }
    print(json.dumps(report, sort_keys=True), flush=True)
    return 0 if mode == "oom" and int(events.get("oom_kill", "0")) > 0 else result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
