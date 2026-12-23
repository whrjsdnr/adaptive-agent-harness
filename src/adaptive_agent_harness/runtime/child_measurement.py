"""Final child wait4 accounting for an explicitly launched Agent, without sampling fiction."""

import hashlib
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path


def agent_execution_argv(plan: dict) -> list[str]:
    """Keep native argv; explicitly prefix every ARM64 child with native QEMU.

    The approved Host runner owns authority, resources and mounts. Constructing
    an argv here grants nothing and does not execute a file.
    """
    argv = plan["agent_argv"]
    if (
        not isinstance(argv, list)
        or not argv
        or any(not isinstance(a, str) or "\0" in a for a in argv)
    ):
        raise ValueError("CHILD_ARGV_INVALID")
    raw = plan.get("qemu_runtime")
    if raw is None:
        if plan.get("target_architecture") in {"arm64", "aarch64"}:
            raise ValueError("QEMU_CHILD_BINDING_REQUIRED")
        return list(argv)
    from adaptive_agent_harness.contracts.arm64 import QemuPythonBinding
    from adaptive_agent_harness.contracts.base import content_hash

    binding = QemuPythonBinding.model_validate(raw)
    if (
        content_hash(raw) != plan.get("qemu_runtime_sha256")
        or plan.get("target_architecture") != "aarch64"
        or argv[0] != binding.python
    ):
        raise ValueError("QEMU_CHILD_CONTRACT_CHANGED")
    return [binding.emulator, "-L", binding.rootfs, *argv]


def verify_qemu_child_files(plan: dict) -> None:
    """Verify exact native host emulator and guest files before Popen, no import."""
    if plan.get("qemu_runtime") is None:
        return
    import struct

    from adaptive_agent_harness.contracts.arm64 import QemuPythonBinding
    from adaptive_agent_harness.harness._utils import read_regular

    binding = QemuPythonBinding.model_validate(plan["qemu_runtime"])
    if (os.geteuid(), os.getegid()) != (binding.uid, binding.gid):
        raise ValueError("QEMU_CHILD_UID_GID_CHANGED")
    if os.environ.get("LD_LIBRARY_PATH") != binding.system_library_path:
        raise ValueError("QEMU_CHILD_LIBRARY_PATH_CHANGED")
    for name, digest, machine, executable in (
        (binding.emulator, binding.emulator_sha256, 62, True),
        (binding.python, binding.python_sha256, 183, True),
        (binding.loader, binding.loader_sha256, 183, True),
    ):
        path = Path(name)
        raw, mode = read_regular(path.parent, path.name, 32 * 1024**2, reject_hardlinks=True)
        if (
            hashlib.sha256(raw).hexdigest() != digest
            or len(raw) < 64
            or raw[:6] != b"\x7fELF\x02\x01"
            or struct.unpack_from("<H", raw, 18)[0] != machine
            or mode & 0o7022
            or not mode & 0o004
            or (executable and not mode & 0o001)
        ):
            raise ValueError("QEMU_CHILD_FILE_HASH_ARCH_OR_MODE_CHANGED:" + name)


def cleanup_owned_work(root: Path) -> dict:
    """Remove owned work only; retain the nested read-only input mount."""
    try:
        for path in root.iterdir():
            if path.name == "input":
                continue
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        if any(p.name != "input" for p in root.iterdir()):
            raise ValueError("Unremoved work member")
    except BaseException as exc:
        raise RuntimeError("CLEANUP_R1_GUEST_FAILED") from exc
    return {"owned_work_removed": True, "input_mount_preserved": True}


class MeasuredChild:
    """A Popen child reaped once with wait4. Does not launch anything on import.

    ru_maxrss is the kernel lifetime maximum for this process, not aggregate tree
    RSS. Descendant CPU is included only when the child itself reaps descendants.
    The caller must separately enforce the container memory/swap/pid boundaries.
    """

    def __init__(self, *args, **kwargs):
        self.measurement = None
        self.owns_group = kwargs.get("start_new_session") is True
        self.measurement_started = time.monotonic()
        self._process = subprocess.Popen(*args, **kwargs)
        self.pid = self._process.pid
        self.args = self._process.args

    @classmethod
    def from_agent_plan(cls, plan: dict, **kwargs):
        argv = agent_execution_argv(plan)
        verify_qemu_child_files(plan)
        if kwargs.get("start_new_session") is not True:
            raise ValueError("CHILD_OWNED_PROCESS_GROUP_REQUIRED")
        return cls(argv, **kwargs)

    @property
    def returncode(self):
        return self._process.returncode

    def poll(self):
        if self.returncode is None:
            pid, status, usage = os.wait4(self.pid, os.WNOHANG)
            if pid:
                self._process.returncode = os.waitstatus_to_exitcode(status)
                end = time.monotonic()
                self.measurement = {
                    "started_monotonic": self.measurement_started,
                    "completed_monotonic": end,
                    "wall_seconds": end - self.measurement_started,
                    "cpu_seconds_final": usage.ru_utime + usage.ru_stime,
                    "lifetime_peak_rss_bytes": usage.ru_maxrss * 1024,
                    "memory_scope": "SINGLE_AGENT_PROCESS_WAIT4_NOT_AGGREGATE_TREE",
                    "exit_code": self.returncode,
                }
        return self.returncode

    def kill(self):
        if self.poll() is None:
            os.kill(self.pid, signal.SIGKILL)

    def terminate(self):
        """Graceful termination of this still-owned child, compatible with cleanup adapters."""
        if self.owns_group:
            return self.signal_group(signal.SIGTERM)
        if self.poll() is None:
            os.kill(self.pid, signal.SIGTERM)
            return True
        return False

    def signal_group(self, signum=signal.SIGTERM):
        """Signal an owned, still-unreaped child group; a completed PID is not a target."""
        if not self.owns_group:
            raise ValueError("CHILD_OWNED_PROCESS_GROUP_REQUIRED")
        if signum not in {signal.SIGTERM, signal.SIGKILL}:
            raise ValueError("CHILD_TERMINATION_SIGNAL_REQUIRED")
        if self.poll() is not None:
            return False
        os.killpg(self.pid, signum)
        return True

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while self.poll() is None:
            if deadline is not None and time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(self.args, timeout)
            time.sleep(0.01)
        return self.returncode
