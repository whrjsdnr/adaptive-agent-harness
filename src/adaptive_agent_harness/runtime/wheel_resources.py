"""Bounded file-boundary pacing; never replaces the independent hard watchdog."""

import math
import os
import time
from collections.abc import Callable
from pathlib import Path

from adaptive_agent_harness.contracts.wheel_resources import PayloadResourcePolicy


def resource_snapshot(guard) -> dict:
    """Reuse host sampler; add read-only local RSS, I/O PSI and cgroup observations."""
    host = guard.sampler.sample().model_dump(mode="json")
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    io = {}
    io_total = {}
    for line in Path("/proc/pressure/io").read_text().splitlines():
        key, *fields = line.split()
        io[key] = float(dict(field.split("=", 1) for field in fields)["avg10"])
        io_total[key] = int(dict(field.split("=", 1) for field in fields)["total"])
    memory_total = {}
    for line in Path("/proc/pressure/memory").read_text().splitlines():
        key, *fields = line.split()
        memory_total[key] = int(dict(field.split("=", 1) for field in fields)["total"])
    groups = [
        line[3:]
        for line in Path("/proc/self/cgroup").read_text().splitlines()
        if line.startswith("0::")
    ]
    if len(groups) != 1 or ".." in Path(groups[0]).parts:
        raise ValueError("PAYLOAD_RESOURCE_CGROUP_UNKNOWN")
    group = Path("/sys/fs/cgroup") / groups[0].lstrip("/")
    limits = {
        name: (group / name).read_text().strip()
        for name in ("memory.max", "memory.current", "pids.max", "pids.current", "cpu.max")
    }
    try:
        memory_events = dict(
            line.split() for line in (group / "memory.events").read_text().splitlines()
        )
        memory_events = {key: int(value) for key, value in memory_events.items()}
    except (FileNotFoundError, PermissionError):
        memory_events = None
    return {
        "host": host,
        "io_full_avg10": io["full"],
        "io_some_avg10": io["some"],
        "rss_bytes": int(status["VmRSS"].split()[0]) * 1024,
        "pid": os.getpid(),
        "ppid": os.getppid(),
        "cgroup": limits,
        "cgroup_memory_events": memory_events,
        "cgroup_is_project_owned": False,
        "host_memory_PSI_total_us": memory_total,
        "host_io_PSI_total_us": io_total,
        "scope": "HOST_GLOBAL_PSI_NOT_CAUSAL_ATTRIBUTION",
    }


def require_payload_supervisor(expected: dict) -> None:
    """A worker must not continue under a dead, reparented or PID-reused supervisor."""
    from adaptive_agent_harness.runtime.rootfs_observer import identity, same_identity

    try:
        parent = identity(os.getppid(), include_io=False)
    except (FileNotFoundError, ProcessLookupError) as error:
        raise ValueError("PAYLOAD_SUPERVISOR_LOST") from error
    if not same_identity(parent, expected) or parent["state"] in {"Z", "T", "t", "X", "x"}:
        raise ValueError("PAYLOAD_SUPERVISOR_LOST")


class PayloadResourceControl:
    """Warnings defer at file boundaries; hard guards run during every bounded wait.

    checkpoint/commit callbacks must either complete durably or raise. No recovery
    of a HALTED session, automatic retry, new approval, or time-budget extension.
    """

    def __init__(
        self,
        policy: PayloadResourcePolicy | dict,
        *,
        sample: Callable[[], dict],
        hard_check: Callable[[], None],
        deadline: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        io_coverage: Callable[[float, float], None] | None = None,
    ) -> None:
        self.policy = PayloadResourcePolicy.model_validate(policy)
        self.sample, self.hard_check = sample, hard_check
        self.deadline, self.clock, self.sleep = deadline, clock, sleep
        self.started = clock()
        self.state = "PREFLIGHT"
        self.last = None
        self.baseline = None
        self.records = []
        self.total_pause = 0.0
        self.files_started = 0
        self.preflight_verified = False
        self.first_failure = None
        self.latest_observation = None
        self.preflight_wait_samples = 0
        self.baseline_cgroup_oom = None
        self.full_pressure_since = None
        self.stream_paced_bytes = 0
        self.stream_pacing_seconds = 0.0
        self.recent_full_stall_percent = None
        self.io_coverage = io_coverage
        self.io_stack = []
        self.io_state_sink = None
        self.io_evidence = []

    def transition(self, state):
        self.state = state
        if self.io_state_sink is not None:
            self.io_state_sink(state)

    def io_start(self, token, operation, target, started):
        if not self.policy.independent_io_observation:
            return
        if self.io_coverage is None:
            raise ValueError("PAYLOAD_IO_INDEPENDENT_OBSERVER_REQUIRED")
        self.check()  # No retroactive lease after an unobserved stall.
        self.io_stack.append(
            {"token": token, "operation": operation, "target": target, "started": started}
        )

    def io_end(self, token, status, *, failure=None):
        if not self.policy.independent_io_observation:
            return
        if not self.io_stack or self.io_stack[-1]["token"] != token:
            raise ValueError("PAYLOAD_IO_TOKEN_MISMATCH")
        try:
            if failure is not None:
                self._halt(failure)
                return
            if self.clock() - self.io_stack[0]["started"] > self.policy.maximum_io_seconds:
                raise TimeoutError("PAYLOAD_IO_OPERATION_DEADLINE")
            if status == "OK":
                self.check()
        except BaseException as error:
            self._halt(error)
            raise
        finally:
            self.io_stack.pop()

    def _halt(self, error):
        self.state = "HALTED"
        if self.io_state_sink is not None:
            try:
                self.io_state_sink("HALTED")
            except Exception as secondary:
                self.io_evidence.append({"state_record_failure": str(secondary)})
        if self.first_failure is None:
            self.first_failure = {
                "type": type(error).__name__,
                "reason": str(error),
                "monotonic": self.clock(),
            }

    def _hard(self):
        if self.clock() >= self.deadline:
            raise TimeoutError("PAYLOAD_RESOURCE_SESSION_DEADLINE")
        self.hard_check()  # Includes independent observer/owner liveness; never suppressed.

    def _poll(self):
        self._hard()
        now = self.clock()
        if self.last is not None and now < self.last["at"]:
            raise ValueError("PAYLOAD_RESOURCE_CLOCK_REVERSED")
        if self.last is not None and now - self.last["at"] < self.policy.sample_seconds:
            return self.last
        if self.last is not None and now - self.last["at"] > 3:
            if not (self.policy.independent_io_observation and self.io_stack and self.io_coverage):
                raise ValueError("PAYLOAD_RESOURCE_OBSERVATION_GAP")
            if now - self.io_stack[0]["started"] > self.policy.maximum_io_seconds:
                raise TimeoutError("PAYLOAD_IO_OPERATION_DEADLINE")
            self.io_coverage(self.last["at"], now)
            self.io_evidence.append(
                {
                    "worker_gap_seconds": now - self.last["at"],
                    "operation": dict(self.io_stack[-1]),
                    "independent_coverage_verified": True,
                }
            )
        data = self.sample()
        if self.clock() - now > 3:
            raise ValueError("PAYLOAD_RESOURCE_SAMPLE_STALL")
        host = data["host"]
        values = [
            host[k]
            for k in (
                "memory_full_avg10",
                "memory_some_avg10",
                "available_bytes",
                "swap_used_bytes",
                "oom_kill_count",
            )
        ]
        values += [data[k] for k in ("rss_bytes", "io_full_avg10", "io_some_avg10")]
        if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values):
            raise ValueError("PAYLOAD_RESOURCE_SAMPLE_UNKNOWN")
        self.latest_observation = {"at": now, "state": self.state, **data}
        totals = data.get("host_memory_PSI_total_us")
        if self.policy.cooperative_io and totals is None:
            raise ValueError("PAYLOAD_RECENT_STALL_COUNTER_REQUIRED")
        if totals is not None and (
            not isinstance(totals, dict)
            or any(type(totals.get(key)) is not int or totals[key] < 0 for key in ("full", "some"))
        ):
            raise ValueError("PAYLOAD_RECENT_STALL_COUNTER_INVALID")
        if totals is not None and self.last is not None:
            before = self.last.get("host_memory_PSI_total_us")
            if before is not None:
                delta = totals["full"] - before["full"]
                if delta < 0 or now <= self.last["at"]:
                    raise ValueError("PAYLOAD_RECENT_STALL_COUNTER_RESET")
                self.recent_full_stall_percent = 100 * delta / ((now - self.last["at"]) * 1e6)
        if (
            host["memory_full_avg10"] > self.policy.hard_full_percent
            or host["memory_some_avg10"] > 20
        ):
            raise ValueError("HOST_MEMORY_PRESSURE")
        if self.policy.memory_profile == "INERT_DEV_TEST_C20":
            if host["memory_full_avg10"] > 10:
                self.full_pressure_since = (
                    now if self.full_pressure_since is None else self.full_pressure_since
                )
                if now - self.full_pressure_since >= 15:
                    raise ValueError("HOST_PAYLOAD_FULL_PSI_SUSTAINED")
            else:
                self.full_pressure_since = None
        if host["available_bytes"] < 3 * 1024**3:
            raise ValueError("PAYLOAD_RESOURCE_AVAILABLE_MEMORY")
        if not host["disk_free_bytes"] or min(host["disk_free_bytes"].values()) < 8 * 1024**3:
            raise ValueError("PAYLOAD_RESOURCE_DISK_RESERVE")
        if self.baseline is None:
            self.baseline = host
        if host["oom_kill_count"] != self.baseline["oom_kill_count"]:
            raise ValueError("PAYLOAD_RESOURCE_OOM_COUNTER_CHANGED")
        if host["swap_used_bytes"] - self.baseline["swap_used_bytes"] > 512 * 1024**2:
            raise ValueError("PAYLOAD_RESOURCE_SWAP_GROWTH")
        cg_events = data.get("cgroup_memory_events")
        if cg_events is not None:
            cg_oom = (cg_events.get("oom_kill", 0), cg_events.get("oom_group_kill", 0))
            if self.baseline_cgroup_oom is None:
                self.baseline_cgroup_oom = cg_oom
            elif cg_oom != self.baseline_cgroup_oom:
                raise ValueError("PAYLOAD_RESOURCE_CGROUP_OOM_CHANGED")
        for kind in ("memory", "pids"):
            limit, current = (data["cgroup"][kind + k] for k in (".max", ".current"))
            if int(current) < 0 or (limit != "max" and int(current) >= int(limit)):
                raise ValueError("PAYLOAD_RESOURCE_CGROUP_LIMIT")
        self._hard()  # Sampling itself must not hide timeout or supervisor loss.
        self.last = {
            "at": now,
            "state": self.state,
            **data,
            "recent_full_stall_percent": self.recent_full_stall_percent,
            "memory_full_warning": host["memory_full_avg10"] >= self.policy.warning_full_percent,
        }
        self.records.append(self.last)
        if len(self.records) > 4000:
            raise ValueError("PAYLOAD_RESOURCE_EVIDENCE_LIMIT")
        return self.last

    def _warning(self, row):
        return (
            row["host"]["memory_full_avg10"] >= self.policy.pause_full_percent
            or row["host"]["memory_some_avg10"] >= self.policy.warning_some_percent
            or row["io_full_avg10"] >= self.policy.warning_io_full_percent
        )

    def _healthy(self, row):
        return (
            row["host"]["memory_full_avg10"] <= self.policy.resume_full_percent
            and row["host"]["memory_some_avg10"] <= self.policy.resume_some_percent
            and row["io_full_avg10"] <= self.policy.resume_io_full_percent
            and (
                not self.policy.cooperative_io
                or (
                    self.recent_full_stall_percent is not None
                    and self.recent_full_stall_percent <= 2
                )
            )
        )

    def preflight(self) -> dict:
        """Ten seconds of healthy observations, not a claim of future stability."""
        try:
            if self.state != "PREFLIGHT" or self.preflight_verified:
                raise ValueError("PAYLOAD_RESOURCE_NO_REACTIVATION")
            start = self.clock()
            healthy_since = None
            while True:
                row = self._poll()
                if not self._healthy(row):
                    if not self.policy.maximum_readiness_wait_seconds:
                        raise ValueError("PAYLOAD_RESOURCE_PREFLIGHT_NOT_HEALTHY")
                    self.preflight_wait_samples += 1
                    healthy_since = None
                else:
                    healthy_since = self.clock() if healthy_since is None else healthy_since
                if (
                    healthy_since is not None
                    and self.clock() - healthy_since >= self.policy.preflight_seconds
                ):
                    self.preflight_verified = True
                    self.state = "RUNNING"
                    return self.snapshot()
                if (
                    self.policy.maximum_readiness_wait_seconds
                    and self.clock() - start >= self.policy.maximum_readiness_wait_seconds
                ):
                    raise TimeoutError("PAYLOAD_RESOURCE_READINESS_WAIT_EXHAUSTED")
                self.sleep(self.policy.sample_seconds)
        except BaseException as error:
            self._halt(error)
            raise

    def check(self) -> dict:
        try:
            if self.state == "HALTED":
                raise ValueError("PAYLOAD_RESOURCE_NO_REACTIVATION")
            return self._poll()
        except BaseException as error:
            self._halt(error)
            raise

    def before_file(
        self, *, checkpoint: Callable[[], None], commit: Callable[[str, dict], None]
    ) -> None:
        """Called before opening the next temp; current file was completed or isolated."""
        self.safe_point(checkpoint=checkpoint, commit=commit)
        try:
            if self.files_started and self.files_started % self.policy.files_per_batch == 0:
                self._hard()
                self.sleep(self.policy.batch_wait_seconds)
                self.check()
            self.files_started += 1
        except BaseException as error:
            self._halt(error)
            raise

    def safe_point(self, *, checkpoint, commit, pending=None):
        """May wait with an isolated temp and stable stream/hash position; never publish it."""
        try:
            if not self.preflight_verified or self.state == "HALTED":
                raise ValueError("PAYLOAD_RESOURCE_PREFLIGHT_REQUIRED")
            row = self.check()
            early_warning = self.policy.cooperative_io and (
                row["host"]["memory_full_avg10"] >= self.policy.warning_full_percent
                or (
                    self.recent_full_stall_percent is not None
                    and self.recent_full_stall_percent >= 5
                )
            )
            if self._warning(row) or early_warning:
                self.transition("PAUSING")
                start = self.clock()
                checkpoint()  # Caller uses only hard checks here; no recursive pause.
                commit(
                    "PAYLOAD_PAUSED",
                    {"sample": row, "monotonic": self.clock(), "pending_private_file": pending},
                )
                self.transition("PAUSED")
                healthy_since = None
                while True:
                    now = self.clock()
                    elapsed = now - start
                    if (
                        elapsed >= self.policy.maximum_pause_seconds
                        or self.total_pause + elapsed >= self.policy.maximum_total_pause_seconds
                    ):
                        raise TimeoutError("PAYLOAD_RESOURCE_PAUSE_BUDGET")
                    row = self.check()
                    if self._healthy(row):
                        healthy_since = now if healthy_since is None else healthy_since
                        if now - healthy_since >= self.policy.healthy_seconds:
                            commit("PAYLOAD_RESUMED", {"sample": row, "monotonic": now})
                            self._hard()
                            self.total_pause += self.clock() - start
                            self.transition("RUNNING")
                            break
                    else:
                        healthy_since = None
                    self.sleep(self.policy.sample_seconds)
        except BaseException as error:
            self._halt(error)
            raise

    def observe(self, kind, amount):
        self.check()
        if self.policy.cooperative_io and kind == "MEMBER_READ_WRITE_HASH" and amount:
            if type(amount) is not int or amount < 0:
                raise ValueError("PAYLOAD_PACING_INVALID_BYTES")
            started = self.clock()
            until = started + amount / self.policy.maximum_stream_bytes_per_second
            while self.clock() < until:
                self.check()
                remaining = until - self.clock()
                if remaining <= 0:
                    break
                self.sleep(min(0.05, remaining))
            self.stream_paced_bytes += amount
            self.stream_pacing_seconds += self.clock() - started

    def snapshot(self) -> dict:
        return {
            "policy": self.policy.model_dump(),
            "state": self.state,
            "preflight_verified": self.preflight_verified,
            "preflight_wait_samples": self.preflight_wait_samples,
            "stream_paced_bytes": self.stream_paced_bytes,
            "stream_pacing_seconds": self.stream_pacing_seconds,
            "recent_full_stall_percent": self.recent_full_stall_percent,
            "healthy_idle_is_not_future_stability": True,
            "total_pause_seconds": self.total_pause,
            "files_started": self.files_started,
            "samples": self.records,
            "memory_full_warning_samples": sum(row["memory_full_warning"] for row in self.records),
            "last_observation": self.latest_observation,
            "first_failure": self.first_failure,
            "io_continuity": self.io_evidence,
            "activity_state": "CHECKPOINTING"
            if self.io_stack and self.io_stack[-1]["operation"] in {"Checkpoint", "Audit Commit"}
            else "IO_IN_PROGRESS"
            if self.io_stack
            else self.state,
            "runtime_verified": False,
        }
