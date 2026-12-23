"""Model-free CPU sandbox probe. Run only under a separate exact sandbox approval."""

import errno
import json
import os
from pathlib import Path


def main():
    def read(path):
        return Path(path).read_text().strip()

    def denied(path):
        try:
            with open(path, "xb") as f:
                f.write(b"probe")
        except OSError as e:
            return e.errno in (errno.EROFS, errno.EACCES, errno.EPERM)
        return False

    # Staged by the approved host driver; never derived from the container itself.
    host_namespace = json.loads(read("/input/host.json"))["user_namespace"]
    status = dict(line.split(":", 1) for line in read("/proc/self/status").splitlines())
    quota, period = read("/sys/fs/cgroup/cpu.max").split()
    checks = {
        "uid": os.geteuid() == 10001,
        "caps": int(status["CapEff"], 16) == 0,
        "no_new_privileges": status["NoNewPrivs"].strip() == "1",
        "seccomp": status["Seccomp"].strip() == "2",
        "user_namespace": os.readlink("/proc/self/ns/user") != host_namespace,
        "network": sorted(p.name for p in Path("/sys/class/net").iterdir()) == ["lo"],
        "memory": read("/sys/fs/cgroup/memory.max") == "2147483648",
        "swap": read("/sys/fs/cgroup/memory.swap.max") == "0",
        "pids": read("/sys/fs/cgroup/pids.max") == "16",
        "cpu": quota != "max" and int(quota) == int(period),
        "root_readonly": denied("/etc/laya-probe-forbidden"),
        "input_readonly": denied("/input/laya-probe-forbidden"),
    }
    with open("/output/probe", "xb") as stream:
        stream.write(b"probe")
    Path("/output/probe").unlink()
    checks["output_writable"] = True
    print(json.dumps({"checks": checks}))
    return 0 if all(checks.values()) else 70


if __name__ == "__main__":
    raise SystemExit(main())
