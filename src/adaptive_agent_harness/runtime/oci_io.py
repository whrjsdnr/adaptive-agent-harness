"""Bounded OCI I/O observation; caller retains its existing watchdog and authority."""

import os
import time
from contextlib import contextmanager
from pathlib import Path

from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler


def process_memory_snapshot() -> dict:
    """Current process and visible cgroup, explicitly not Docker daemon attribution."""

    def read(path):
        try:
            return path.read_text()[:32768]
        except OSError:
            return None

    fields = {}
    for line in (read(Path("/proc/self/status")) or "").splitlines():
        key, _, value = line.partition(":")
        if key in {"VmRSS", "VmHWM", "VmSwap"}:
            fields[key] = int(value.split()[0]) * 1024
    group = None
    for line in (read(Path("/proc/self/cgroup")) or "").splitlines():
        if line.startswith("0::"):
            relative = line[3:].lstrip("/")
            if ".." not in Path(relative).parts:
                group = Path("/sys/fs/cgroup") / relative
    values = {}
    if group is not None:
        for name in [
            "memory.current",
            "memory.peak",
            "memory.swap.current",
            "memory.stat",
            "io.stat",
        ]:
            raw = read(group / name)
            if raw is not None and name != "io.stat":
                if name == "memory.stat":
                    values[name] = {
                        k: int(v)
                        for k, v in map(str.split, raw.splitlines())
                        if k in {"anon", "file"}
                    }
                else:
                    values[name] = int(raw) if raw.strip().isdigit() else None
            else:
                values[name] = raw
    return {
        "process": fields,
        "cgroup_path": str(group) if group else None,
        "cgroup": values,
        "cgroup_scope": "VISIBLE_GROUP_NOT_EXCLUSIVE_TO_THIS_STAGE",
        "process_io": read(Path("/proc/self/io")),
    }


def docker_load_memory_snapshot(
    proc_root=Path("/proc"), cgroup_root=Path("/sys/fs/cgroup")
) -> dict:
    """Read-only /proc telemetry; no Docker API, signals, cmdlines or environment."""
    processes = []
    errors = []
    for directory in sorted(proc_root.iterdir()):
        if not directory.name.isdigit():
            continue
        try:
            name = (directory / "comm").read_text().strip()
            if name not in {"dockerd", "containerd", "docker"}:
                continue
            identity = (directory / "stat").read_text().rsplit(")", 1)[1].split()[19]
            fields = {}
            for line in (directory / "status").read_text().splitlines():
                key, _, value = line.partition(":")
                if key in {"VmRSS", "VmHWM", "VmSwap"}:
                    fields[key] = int(value.split()[0]) * 1024
            group = None
            for line in (directory / "cgroup").read_text().splitlines():
                if line.startswith("0::") and ".." not in Path(line[3:]).parts:
                    group = cgroup_root / line[3:].lstrip("/")
            values = {}
            for key in (
                "memory.current",
                "memory.peak",
                "memory.stat",
                "memory.swap.current",
                "memory.events",
                "memory.pressure",
                "io.stat",
            ):
                try:
                    raw = (group / key).read_text() if group else None
                    if raw is not None and key == "memory.stat":
                        raw = "\n".join(
                            line
                            for line in raw.splitlines()
                            if line.split()[0]
                            in {"anon", "file", "file_dirty", "file_writeback", "slab"}
                        )
                    values[key] = raw[:1024] if raw is not None else None
                except OSError:
                    values[key] = None
            try:
                io = (directory / "io").read_text()[:1024]
            except OSError:
                io = None
            if identity != (directory / "stat").read_text().rsplit(")", 1)[1].split()[19]:
                raise ValueError("PROCESS_IDENTITY_CHANGED")
            processes.append(
                {
                    "pid": int(directory.name),
                    "comm": name,
                    "starttime": identity,
                    "memory_bytes": fields,
                    "process_io": io,
                    "cgroup": str(group) if group else None,
                    "cgroup_values": values,
                }
            )
            if len(processes) >= 8:
                break
        except (OSError, ValueError, IndexError) as exc:
            errors.append({"pid": directory.name, "error": type(exc).__name__})
    return {
        "processes": processes,
        "errors": errors[:16],
        "scope": "CURRENT_PROC_VISIBLE_NOT_EXCLUSIVE_CGROUP_NOT_HISTORICAL",
        "WSL_host_total": None,
        "daemon_hard_limits_enforced": False,
    }


def load_daemon_continuity(previous: dict, current: dict) -> str | None:
    """Losing an observed daemon is protection, not permission to restart it."""

    def identities(snapshot):
        return {
            (p["comm"], p["pid"], p["starttime"])
            for p in snapshot["processes"]
            if p["comm"] in {"dockerd", "containerd"}
        }

    if not identities(previous) <= identities(current):
        return "HOST_LOAD_DAEMON_IDENTITY_OR_OBSERVATION_LOST"
    return None


class OCIIOControl:
    """One bounded read/copy budget, sampled per phase; never grants execution."""

    def __init__(
        self,
        *,
        deadline: float,
        observe,
        bytes_per_second=2 * 1024**2,
        chunk_bytes=1024**2,
        sample=None,
        clock=time.monotonic,
        sleep=time.sleep,
    ):
        if not 0 < chunk_bytes <= 1024**2 or not 0 < bytes_per_second <= 8 * 1024**2:
            raise ValueError("OCI_IO_BOUNDS_INVALID")
        self.deadline, self.observe, self.clock, self.sleep = deadline, observe, clock, sleep
        self.rate, self.chunk = bytes_per_second, chunk_bytes
        sampler = LinuxBuildHostSampler((Path.cwd(),), observe_oom=True)
        self.sample = sample or (
            lambda: {"host": sampler.sample().model_dump(mode="json"), **process_memory_snapshot()}
        )
        self.started = clock()
        self.bytes = 0
        self.cache_advice_bytes = 0
        self.cache_advice_failures = 0
        self.phases = []
        self.current = None

    def check(self):
        self.observe()
        if self.clock() >= self.deadline:
            raise TimeoutError("OCI_IO_DEADLINE")

    def snapshot(self):
        value = {"monotonic": self.clock(), **self.sample()}
        if self.current is not None:
            phase = self.current
            phase["samples"] += 1
            phase["latest"] = value
            if phase["before"] is None:
                phase["before"] = value
            for key, source in [
                ("RSS", value.get("process", {}).get("VmRSS")),
                ("cgroup_current", value.get("cgroup", {}).get("memory.current")),
                ("cgroup_peak", value.get("cgroup", {}).get("memory.peak")),
                ("cgroup_anon", (value.get("cgroup", {}).get("memory.stat") or {}).get("anon")),
                ("cgroup_file", (value.get("cgroup", {}).get("memory.stat") or {}).get("file")),
                ("PSI_some", value.get("host", {}).get("memory_some_avg10")),
                ("PSI_full", value.get("host", {}).get("memory_full_avg10")),
            ]:
                if source is not None:
                    phase["observed_max"][key] = max(phase["observed_max"].get(key, source), source)
        return value

    @contextmanager
    def phase(self, name: str):
        self.check()
        if self.current is not None or len(self.phases) >= 256:
            raise ValueError("OCI_PHASE_LIMIT_OR_NESTING")
        row = {
            "stage": name,
            "start": self.clock(),
            "bytes": 0,
            "samples": 0,
            "before": None,
            "latest": None,
            "observed_max": {},
            "completed": False,
            "process_cpu_start": time.process_time(),
        }
        self.phases.append(row)
        self.current = row
        try:
            self.snapshot()
            yield
            self.check()
            row["completed"] = True
        except BaseException as error:
            row["first_error"] = type(error).__name__ + ":" + str(error)
            raise
        finally:
            try:
                self.snapshot()
            except BaseException as error:
                row["sampling_error"] = type(error).__name__ + ":" + str(error)
                if "first_error" not in row:
                    row["completed"] = False
                    raise
            finally:
                row["end"] = self.clock()
                row["seconds"] = row["end"] - row["start"]
                row["process_cpu_seconds"] = time.process_time() - row["process_cpu_start"]
                self.current = None

    def advance(self, size: int):
        self.check()
        if not 0 <= size <= self.chunk:
            raise ValueError("OCI_CHUNK_LIMIT")
        self.bytes += size
        if self.current is not None:
            self.current["bytes"] += size
        while True:
            self.check()
            remaining = self.started + self.bytes / self.rate - self.clock()
            if remaining <= 0:
                break
            self.sleep(min(0.05, remaining))
        if self.current is not None and self.clock() - self.current["latest"]["monotonic"] >= 0.25:
            self.snapshot()

    def release_read_cache(self, stream, offset: int, size: int):
        if hasattr(os, "posix_fadvise"):
            try:
                os.posix_fadvise(stream.fileno(), offset, size, os.POSIX_FADV_DONTNEED)
                self.cache_advice_bytes += size
            except OSError:
                self.cache_advice_failures += 1

    def report(self) -> dict:
        return {
            "bytes": self.bytes,
            "chunk_bytes": self.chunk,
            "bytes_per_second": self.rate,
            "cache_advice_bytes": self.cache_advice_bytes,
            "cache_advice_failures": self.cache_advice_failures,
            "phases": self.phases,
            "scope": "CURRENT_PROCESS_AND_VISIBLE_GROUP; HOST_GLOBAL_PSI",
            "layer_decompression": False,
            "authority": False,
        }


def assess_staging_pressure_window(
    samples: list[dict], *, threshold=10.0, seconds=2.0, consecutive=3
) -> dict:
    """Offline future-policy candidate only; NEVER weakens active Watchdog decisions.

    PSI avg10 already summarizes a window. Insufficient follow-up is UNKNOWN,
    not evidence that a protection stop was transient or safe to override.
    """
    if threshold != 10.0 or seconds < 2 or consecutive < 3:
        raise ValueError("STAGING_PRESSURE_CANDIDATE_BOUNDS")
    start = None
    count = 0
    last = None
    baseline_swap = None
    baseline_oom = None
    result = "BELOW_THRESHOLD"
    duration = 0.0
    for sample in samples:
        t = sample["monotonic_seconds"]
        if last is not None and t <= last:
            raise ValueError("STAGING_PRESSURE_TIME_ORDER")
        gap = last is not None and t - last > 1.5
        last = t
        if baseline_swap is None:
            baseline_swap = sample["swap_used_bytes"]
            baseline_oom = sample.get("oom_kill_count")
        if (
            sample["available_bytes"] < 1024**3
            or sample["swap_used_bytes"] - baseline_swap > 512 * 1024**2
            or (
                baseline_oom is not None
                and sample.get("oom_kill_count", baseline_oom) > baseline_oom
            )
        ):
            return {
                "assessment": "IMMEDIATE_PROTECTION",
                "enforced": False,
                "historical_stop_unchanged": True,
            }
        if sample["memory_full_avg10"] > threshold:
            if start is None or gap:
                start = t
                count = 0
            count += 1
            duration = t - start
            result = (
                "SUSTAINED_PRESSURE"
                if duration >= seconds and count >= consecutive
                else "INSUFFICIENT_WINDOW_UNKNOWN"
            )
        else:
            start = None
            count = 0
            duration = 0.0
            result = "BELOW_THRESHOLD"
    return {
        "assessment": result,
        "seconds_above_observed": duration,
        "consecutive_observations": count,
        "threshold_unchanged": 10.0,
        "enforced": False,
        "historical_stop_unchanged": True,
    }


def camera_memory_snapshot(proc_root=Path("/proc"), cgroup_root=Path("/sys/fs/cgroup")) -> dict:
    """Bounded read-only host/daemon diagnostics; missing historical attribution stays unknown."""
    daemon = docker_load_memory_snapshot(proc_root, cgroup_root)
    selected = {
        "MemAvailable",
        "MemFree",
        "Cached",
        "Buffers",
        "Dirty",
        "Writeback",
        "SwapTotal",
        "SwapFree",
        "SReclaimable",
        "AnonPages",
        "Shmem",
    }
    memory = {}
    errors = []
    try:
        for line in (proc_root / "meminfo").read_text().splitlines():
            key, _, raw = line.partition(":")
            if key in selected:
                memory[key] = int(raw.split()[0]) * 1024
    except (OSError, ValueError, IndexError) as exc:
        errors.append("meminfo:" + type(exc).__name__)
    try:
        pressure = (proc_root / "pressure/memory").read_text()[:1024]
    except OSError as exc:
        pressure = None
        errors.append("pressure:" + type(exc).__name__)
    return {
        "host_meminfo_bytes": memory,
        "host_memory_pressure_raw": pressure,
        "daemons": daemon,
        "errors": errors,
        "scope": "HOST_GLOBAL_AND_DAEMON_CURRENT; not Camera attribution or WSL physical host totals",
    }
