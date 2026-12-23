"""Read-only Linux admission samples, not a scheduler or CPU availability guarantee."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID

from adaptive_agent_harness.contracts.base import known
from adaptive_agent_harness.contracts.profiles import ResourceLimits
from adaptive_agent_harness.contracts.scheduling import HostResourceAvailability


def _unified_hierarchy_root() -> bool:
    """Only a visible complete cgroup2 hierarchy has no hidden ancestor quota.

    The v2 hierarchy root legitimately lacks cpu.max/memory.max. An arbitrary
    missing child file, a delegated mount or an unreadable control is UNKNOWN.
    """
    entries = Path("/proc/self/mountinfo").read_text().splitlines()
    mounted = any(
        len(parts := line.split(" - ", 1)) == 2
        and parts[0].split()[3:5] == ["/", "/sys/fs/cgroup"]
        and parts[1].split()[0] == "cgroup2"
        for line in entries
    )
    return mounted and {"cpu", "memory"} <= set(
        Path("/sys/fs/cgroup/cgroup.controllers").read_text().split()
    )


def sample_admission_pool(
    capacity: ResourceLimits, reservations: dict[UUID, ResourceLimits]
) -> HostResourceAvailability:
    """Managed pool includes held reservations; UNKNOWN blocks new admission.

    Host MemAvailable and cgroup remaining are sampled, never promised. Configured
    budgets bound admission even when the host has more resources. CPU affinity and
    quota are allocation ceilings, not measurements of idle CPU or performance.
    """
    try:
        if os.name != "posix" or not Path("/proc/meminfo").is_file():
            return HostResourceAvailability()
        cpu = float(len(os.sched_getaffinity(0)))
        meminfo = dict(
            line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines()
        )
        ram = int(meminfo["MemAvailable"].split()[0]) * 1024
        entries = Path("/proc/self/cgroup").read_text().splitlines()
        relative = next(e[3:] for e in entries if e.startswith("0::"))
        if ".." in Path(relative).parts:
            return HostResourceAvailability()
        group = Path("/sys/fs/cgroup") / relative.lstrip("/")
        # Check every ancestor: a leaf with 'max' does not erase a parent limit.
        while group.is_relative_to("/sys/fs/cgroup"):
            root = group == Path("/sys/fs/cgroup")
            try:
                memory = (group / "memory.max").read_text().strip()
            except FileNotFoundError:
                if not root or not _unified_hierarchy_root():
                    raise
                memory = "max"  # Verified kernel hierarchy root, not a missing child limit.
            if memory != "max":
                ram = min(ram, max(0, int(memory) - int((group / "memory.current").read_text())))
            try:
                quota, period = (group / "cpu.max").read_text().split()
            except FileNotFoundError:
                if not root or not _unified_hierarchy_root():
                    raise
                quota, period = "max", "100000"
            if quota != "max":
                cpu = min(cpu, int(quota) / int(period))
            if root:
                break
            group = group.parent
        return HostResourceAvailability(
            cpu_cores=known(
                min(capacity.cpu_cores, cpu), "Linux affinity/cgroup allocation ceiling", "MEASURED"
            ),
            ram_bytes=known(
                min(capacity.ram_bytes, ram + sum(r.ram_bytes for r in reservations.values())),
                "Linux MemAvailable/cgroup remaining plus held managed reservations",
                "MEASURED",
            ),
        )
    except (OSError, ValueError, KeyError, StopIteration):
        return HostResourceAvailability()
