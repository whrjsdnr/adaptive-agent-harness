"""Read-only installation capacity observations; no container/configuration changes."""

import shutil
from pathlib import Path

from adaptive_agent_harness.contracts.base import EvidenceKind, known
from adaptive_agent_harness.contracts.installation_resources import (
    InstallationHostCapacity,
    InstallationResourceAssessment,
)

from .host import TargetProfiler


def observe_installation_capacity(path: Path, *, docker_info: dict | None = None):
    host = TargetProfiler().profile_host()
    result = dict(host=host)

    def measured(value, source):
        return known(value, source, EvidenceKind.MEASURED)

    try:
        lines = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        result["available_ram_bytes"] = measured(
            int(lines["MemAvailable"].split()[0]) * 1024, "/proc/meminfo:MemAvailable"
        )
    except (OSError, ValueError, KeyError):
        pass
    try:
        result["disk_free_bytes"] = measured(shutil.disk_usage(path).free, "statvfs:managed-parent")
        result["tmpfs_available"] = measured(
            "tmpfs" in Path("/proc/filesystems").read_text().split(), "/proc/filesystems"
        )
    except OSError:
        pass
    try:
        group = next(
            line.split(":", 2)[2]
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        )
        root = Path("/sys/fs/cgroup")
        current = root / group.lstrip("/")
        if ".." in current.parts:
            raise ValueError("CGROUP_PATH_ESCAPE")
        limits, headroom = [], []
        observed = False
        for parent in (current, *current.parents):
            if not parent.is_relative_to(root):
                break
            file = parent / "memory.max"
            if not file.exists():
                continue
            value = file.read_text().strip()
            observed = True
            if value != "max":
                limit = int(value)
                limits.append(limit)
                try:
                    headroom.append(max(0, limit - int((parent / "memory.current").read_text())))
                except OSError:
                    pass
        if observed:
            result["cgroup_memory_unlimited"] = measured(
                not limits, "cgroup-v2:all-visible-ancestors"
            )
        if limits:
            result["cgroup_memory_limit_bytes"] = measured(
                min(limits), "cgroup-v2:minimum-visible-memory.max"
            )
        if headroom:
            result["cgroup_memory_headroom_bytes"] = measured(
                min(headroom), "cgroup-v2:minimum-visible-headroom"
            )
    except (OSError, ValueError, StopIteration):
        pass
    for key, field in (("MemTotal", "docker_ram_bytes"), ("NCPU", "docker_cpu_cores")):
        value = (docker_info or {}).get(key)
        if type(value) is int and value > 0:
            result[field] = measured(value, "local-Docker-daemon:" + key)
    return InstallationHostCapacity(**result)


def assess_installation_capacity(
    capacity, *, ram_bytes, output_bytes, persistent_bytes=7 * 1024**3
):
    reasons = []
    unknown = []
    for name, fact in (
        ("HOST_TOTAL_RAM", capacity.host.hardware.resources.ram_bytes),
        ("HOST_AVAILABLE_RAM", capacity.available_ram_bytes),
        ("DOCKER_RAM", capacity.docker_ram_bytes),
    ):
        if fact.value is None:
            unknown.append(name + "_UNKNOWN")
        elif ram_bytes > fact.value:
            reasons.append(name + "_INSUFFICIENT")
    if capacity.cgroup_memory_unlimited.value is not True:
        for name, fact in (
            ("CGROUP_RAM", capacity.cgroup_memory_limit_bytes),
            ("CGROUP_HEADROOM", capacity.cgroup_memory_headroom_bytes),
        ):
            if fact.value is None:
                unknown.append(name + "_UNKNOWN")
            elif ram_bytes > fact.value:
                reasons.append(name + "_INSUFFICIENT")
    if output_bytes > ram_bytes // 2:
        reasons.append("TMPFS_EXCEEDS_HALF_MEMORY_BUDGET")
    if capacity.tmpfs_available.value is not True:
        unknown.append("TMPFS_SUPPORT_NOT_CONFIRMED")
    return InstallationResourceAssessment(
        status="BLOCKED" if reasons else "UNKNOWN" if unknown else "CAPACITY_POSSIBLE",
        reasons=tuple(reasons + unknown),
        requested_ram_bytes=ram_bytes,
        requested_output_bytes=output_bytes,
        persistent_candidate_bytes=persistent_bytes,
        persistent_disk_space_sufficient=None
        if capacity.disk_free_bytes.value is None
        else capacity.disk_free_bytes.value >= persistent_bytes,
    )
