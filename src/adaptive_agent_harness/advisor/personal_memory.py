"""Personal-only delegated cgroup v2 memory controller; never enables host controllers.

This is resource enforcement for trusted local code, not a security sandbox against
another process with the same UID. No cgroup is touched on import or during inspection.
"""

import os
import time
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.harness._utils import no_symlink_ancestors

CGROUP_ROOT = Path("/sys/fs/cgroup")
RAM_BYTES = 2147483648


class PersonalMemoryCgroup:
    def __init__(self, parent, request_id):
        self.parent = Path(parent) if parent else None
        self.name = f"aah-laya-{UUID(str(request_id))}"
        self.parent_fd = self.fd = None
        self.created = False
        self.verified = False
        self.before = None
        self.identity = None

    def _read(self, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.fd)
        try:
            raw = os.read(fd, 65537)
            if len(raw) > 65536:
                raise ValueError("PERSONAL_CGROUP_READ_LIMIT")
            return raw.decode().strip()
        finally:
            os.close(fd)

    def _write(self, name, value):
        fd = os.open(name, os.O_WRONLY | os.O_NOFOLLOW, dir_fd=self.fd)
        try:
            raw = str(value).encode()
            if os.write(fd, raw) != len(raw):
                raise ValueError("PERSONAL_CGROUP_SHORT_WRITE")
        finally:
            os.close(fd)

    def create(self):
        if self.parent is None or not self.parent.is_relative_to(CGROUP_ROOT):
            raise ValueError("PERSONAL_CGROUP_DELEGATION_REQUIRED")
        no_symlink_ancestors(self.parent)
        self.parent_fd = os.open(self.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(self.parent_fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("PERSONAL_CGROUP_PRIVATE_DELEGATION_REQUIRED")
        # Do not change subtree_control, permissions, or the caller's membership.
        self.fd = self.parent_fd
        if "memory" not in self._read("cgroup.subtree_control").split():
            raise ValueError("PERSONAL_CGROUP_MEMORY_NOT_DELEGATED")
        os.mkdir(self.name, mode=0o700, dir_fd=self.parent_fd)
        self.created = True
        self.fd = os.open(
            self.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.parent_fd
        )
        self.identity = os.fstat(self.fd)
        if self._read("cgroup.type") != "domain":
            raise ValueError("PERSONAL_CGROUP_DOMAIN_REQUIRED")
        for name, value in (
            ("memory.max", RAM_BYTES),
            ("memory.swap.max", 0),
            ("memory.oom.group", 1),
        ):
            self._write(name, value)
            if self._read(name) != str(value):
                raise ValueError("PERSONAL_CGROUP_LIMIT_NOT_APPLIED")
        # Required so descendants that create another process group are killed too.
        kill_fd = os.open("cgroup.kill", os.O_WRONLY | os.O_NOFOLLOW, dir_fd=self.fd)
        os.close(kill_fd)
        self.before = self.snapshot()
        if self._read("cgroup.procs") or self.before["current_bytes"] != 0:
            raise ValueError("PERSONAL_CGROUP_NOT_EMPTY")
        self.verified = True

    def attach(self, pid):
        if not self.verified or pid <= 0:
            raise ValueError("PERSONAL_CGROUP_NOT_READY")
        self._write("cgroup.procs", pid)
        if str(pid) not in self._read("cgroup.procs").split():
            raise ValueError("PERSONAL_CGROUP_ATTACH_FAILED")
        if self._read("memory.max") != str(RAM_BYTES):
            raise ValueError("PERSONAL_CGROUP_LIMIT_CHANGED")

    def snapshot(self):
        events = dict(line.split() for line in self._read("memory.events").splitlines())
        current = int(self._read("memory.current"))
        peak = int(self._read("memory.peak"))
        parsed = {k: int(v) for k, v in events.items()}
        if min(current, peak, *parsed.values()) < 0 or "oom_kill" not in parsed:
            raise ValueError("PERSONAL_CGROUP_EVENTS_INVALID")
        return {"current_bytes": current, "peak_bytes": peak, "events": parsed}

    def kill(self):
        if self.created and self.fd != self.parent_fd:
            self._write("cgroup.kill", 1)

    def cleanup(self, *, deadline=None):
        """Return false on remaining descendants or any uncertainty; never remove others."""
        try:
            if self.created:
                if self.fd == self.parent_fd or self.identity is None:
                    return False  # Child open failed; preserve unknown group for review.
                self.kill()
                deadline = time.monotonic() + 5 if deadline is None else deadline
                while (
                    dict(line.split() for line in self._read("cgroup.events").splitlines()).get(
                        "populated"
                    )
                    != "0"
                ):
                    if time.monotonic() >= deadline:
                        return False
                    time.sleep(0.01)
                info = os.stat(self.name, dir_fd=self.parent_fd, follow_symlinks=False)
                if (info.st_dev, info.st_ino) != (self.identity.st_dev, self.identity.st_ino):
                    return False
                os.rmdir(self.name, dir_fd=self.parent_fd)
                self.created = False
            return True
        except (OSError, ValueError):
            return False
        finally:
            for fd in {self.fd, self.parent_fd} - {None}:
                os.close(fd)
            self.fd = self.parent_fd = None
