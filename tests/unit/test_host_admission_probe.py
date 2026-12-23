"""Linux cgroup admission evidence; no processes, containers or policy changes."""

from pathlib import Path

from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.runtime.host_resources import sample_admission_pool


def filesystem(monkeypatch, *, mounted_root="/", missing_leaf=False, denied=False, limited=False):
    files = {
        "/proc/meminfo": "MemAvailable: 4000 kB\n",
        "/proc/self/cgroup": "0::/init.scope\n",
        "/proc/self/mountinfo": f"12 1 0:1 {mounted_root} /sys/fs/cgroup rw - cgroup2 cgroup2 rw\n",
        "/sys/fs/cgroup/cgroup.controllers": "cpu memory pids\n",
        "/sys/fs/cgroup/init.scope/memory.max": "1000000" if limited else "max",
        "/sys/fs/cgroup/init.scope/memory.current": "800000",
        "/sys/fs/cgroup/init.scope/cpu.max": "50000 100000" if limited else "max 100000",
    }
    if missing_leaf:
        del files["/sys/fs/cgroup/init.scope/cpu.max"]
    original = Path.read_text

    def read(path, *args, **kwargs):
        value = str(path)
        if value in files:
            return files[value]
        if value in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/cpu.max") or value.startswith(
            "/sys/fs/cgroup/init.scope/"
        ):
            if denied:
                raise PermissionError
            raise FileNotFoundError
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr("os.sched_getaffinity", lambda _: {0, 1})


def test_verified_full_hierarchy_root_absence_does_not_hide_child_limits(monkeypatch):
    filesystem(monkeypatch, limited=True)
    pool = sample_admission_pool(ResourceLimits(cpu_cores=2, ram_bytes=2_000_000), {})
    assert pool.cpu_cores.value == 0.5
    assert pool.ram_bytes.value == 200_000
    assert pool.cpu_cores.evidence == pool.ram_bytes.evidence == "MEASURED"


def test_missing_leaf_limit_is_unknown(monkeypatch):
    filesystem(monkeypatch, missing_leaf=True)
    pool = sample_admission_pool(ResourceLimits(cpu_cores=2, ram_bytes=2_000_000), {})
    assert pool.cpu_cores.value is pool.ram_bytes.value is None


def test_hidden_parent_hierarchy_is_unknown(monkeypatch):
    filesystem(monkeypatch, mounted_root="/delegated/host")
    pool = sample_admission_pool(ResourceLimits(cpu_cores=2, ram_bytes=2_000_000), {})
    assert pool.cpu_cores.value is pool.ram_bytes.value is None


def test_unreadable_root_control_is_not_unlimited(monkeypatch):
    filesystem(monkeypatch, denied=True)
    pool = sample_admission_pool(ResourceLimits(cpu_cores=2, ram_bytes=2_000_000), {})
    assert pool.cpu_cores.value is pool.ram_bytes.value is None
