"""Inert namespace observation fixture. Execute only under a new explicit review."""

import json
import os
from pathlib import Path


def main():
    def read(name):
        try:
            return Path(name).read_text().strip()
        except OSError:
            return None

    paths = {
        "pids_max": "/sys/fs/cgroup/pids.max",
        "memory_max": "/sys/fs/cgroup/memory.max",
        "cpu_max": "/sys/fs/cgroup/cpu.max",
        "uid_map": "/proc/self/uid_map",
        "gid_map": "/proc/self/gid_map",
        "interfaces": "/proc/net/dev",
        "status": "/proc/self/status",
    }
    evidence = {key: read(path) for key, path in paths.items()}
    evidence["uid"] = os.getuid()
    evidence["gid"] = os.getgid()
    evidence["namespaces"] = {
        name: os.readlink("/proc/self/ns/" + name) for name in ("user", "pid", "net", "mnt", "ipc")
    }
    try:
        # Exclusive inert probe; expected EROFS, never overwrite any input.
        fd = os.open("/aah-write-probe", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError as exc:
        evidence["root_write_errno"] = exc.errno
    else:
        os.close(fd)
        evidence["root_write_errno"] = None
    evidence["scope"] = "OBSERVATION_ONLY_NOT_RUNTIME_AUTHORITY"
    print(json.dumps(evidence, sort_keys=True))


if __name__ == "__main__":
    main()
