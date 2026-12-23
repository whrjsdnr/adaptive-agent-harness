"""Generated Harness child launcher. Executes the packaged, unmodified Fixture."""

import hashlib
import json
import os
import signal
import sys
import time
from pathlib import Path


def checked_json(path, limit=1024**2):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("STANDALONE_INPUT_INVALID")
    return json.loads(path.read_bytes())


def verify_binding(binding, root=Path("/opt/agent")):
    if set(binding) != {"argv", "source_files", "profile_sha256", "timeout_seconds"}:
        raise ValueError("STANDALONE_BINDING_INVALID")
    expected = [
        "/usr/bin/python3",
        "-B",
        "-u",
        "/opt/agent/app.py",
        "--role",
        "reader",
        "--profile",
        "/opt/harness/px4-profile.json",
        "--profile-sha256",
        binding["profile_sha256"],
    ]
    if binding["argv"] != expected or binding["timeout_seconds"] != 60:
        raise ValueError("STANDALONE_FIXED_READER_REQUIRED")
    observed = {}
    for relative, digest in binding["source_files"].items():
        p = Path(relative)
        if p.is_absolute() or ".." in p.parts or len(p.parts) != 1:
            raise ValueError("STANDALONE_SOURCE_ESCAPE")
        path = root / p
        if path.is_symlink() or path.stat().st_size > 65536:
            raise ValueError("STANDALONE_SOURCE_INVALID")
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != digest:
            raise ValueError("STANDALONE_SOURCE_CHANGED")
        observed[relative] = actual
    if "app.py" not in observed:
        raise ValueError("STANDALONE_AGENT_MISSING")
    return observed


def main():
    binding = checked_json("/opt/harness/agent-binding.json")
    sources = verify_binding(binding)
    stop = [False]
    old = {
        sig: signal.signal(sig, lambda *_: stop.__setitem__(0, True))
        for sig in (signal.SIGTERM, signal.SIGINT)
    }
    child = os.fork()
    if child == 0:
        for sig in old:
            signal.signal(sig, signal.SIG_DFL)
        try:
            # Same process group as the owned launcher: the supervisor's group
            # cleanup also reaches the Agent if the launcher is terminated.
            os.execvpe(binding["argv"][0], binding["argv"], os.environ)
        except BaseException as error:
            print("STANDALONE_EXEC_FAILED:" + type(error).__name__, file=sys.stderr, flush=True)
            os._exit(127)
    started = time.monotonic()
    deadline = started + binding["timeout_seconds"]
    usage = None
    timeout, sampled = False, None
    try:
        while True:
            pid, status, usage_row = os.wait4(child, os.WNOHANG)
            if pid:
                usage = usage_row
                break
            try:
                values = dict(
                    line.split(":", 1)
                    for line in Path(f"/proc/{child}/status").read_text().splitlines()
                    if ":" in line
                )
                memory = sum(
                    int(values[k].split()[0]) * 1024 for k in ("VmRSS", "VmSwap") if k in values
                )
                sampled = max(sampled or 0, memory)
            except FileNotFoundError:
                pass
            if stop[0] or time.monotonic() >= deadline:
                timeout = not stop[0]
                os.kill(child, signal.SIGTERM)
                until = time.monotonic() + 1
                while time.monotonic() < until:
                    pid, status, usage_row = os.wait4(child, os.WNOHANG)
                    if pid:
                        usage = usage_row
                        break
                    time.sleep(0.01)
                if usage is None:
                    os.kill(child, signal.SIGKILL)
                    _, status, usage = os.wait4(child, 0)
                break
            time.sleep(0.05)
    finally:
        if usage is None:
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.wait4(child, 0)
        for sig, handler in old.items():
            signal.signal(sig, handler)
    code = os.waitstatus_to_exitcode(status)
    kernel = {
        key: Path("/sys/fs/cgroup", key).read_text().strip()
        for key in ("cpu.max", "memory.max", "memory.swap.max", "pids.max")
    }
    result = {
        "argv": binding["argv"],
        "source_files": sources,
        "exit_code": code,
        "timeout": timeout,
        "final_cpu_seconds": usage.ru_utime + usage.ru_stime,
        "lifetime_rss_bytes": usage.ru_maxrss * 1024,
        "lifetime_rss_swap_bytes": usage.ru_maxrss * 1024
        if kernel["memory.swap.max"] == "0"
        else None,
        "sampled_rss_swap_bytes": sampled,
        "kernel_limits": kernel,
        "scope": "Packaged Agent child; shared simulation container quota, not a separate Agent cgroup",
        "child_reaped": True,
        "wall_seconds": time.monotonic() - started,
    }
    with Path("/work/standalone-agent.json").open("x") as stream:
        json.dump(result, stream, allow_nan=False)
    return 1 if code < 0 else code


if __name__ == "__main__":
    raise SystemExit(main())
