"""Sampled Linux process-tree protection, not a kernel memory limit or sandbox."""

from __future__ import annotations

import os
import select
import signal
import time
from pathlib import Path
from time import monotonic as observation_clock
from typing import TYPE_CHECKING

from .personal_proc import group_memory

if TYPE_CHECKING:
    from adaptive_agent_harness.contracts.personal_laya import PersonalLayaPlan


def system_memory() -> tuple[int, int]:
    values = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    available, total, free = (
        int(values[k].split()[0]) * 1024 for k in ("MemAvailable", "SwapTotal", "SwapFree")
    )
    if min(available, total, free) < 0 or free > total:
        raise ValueError("PERSONAL_MEMORY_SAMPLE_INVALID")
    return available, total - free


def process_table() -> dict[int, dict[str, int | bool]]:
    """Read same-UID identities without command lines, env or unrelated memory contents."""
    table = {}
    for count, item in enumerate(Path("/proc").iterdir()):
        if count > 65536:
            raise ValueError("PERSONAL_PROCESS_TABLE_LIMIT")
        if not item.name.isdigit():
            continue
        try:
            if item.stat().st_uid != os.getuid():
                continue
            fields = (item / "stat").read_text().rsplit(") ", 1)[1].split()
            table[int(item.name)] = {
                "start": int(fields[19]),
                "parent": int(fields[1]),
                "group": int(fields[2]),
                "zombie": fields[0] == "Z",
                "state": fields[0],
            }
        except (FileNotFoundError, ProcessLookupError):
            continue
    return table


class RssMemoryWatchdog:
    def __init__(self, plan: PersonalLayaPlan) -> None:
        self.plan = plan
        self.root_pid = None
        self.owned_child_reaped = False
        self.identities = {}
        self.verified = False
        self.root_memory_observed = False
        self.sampling_pid = None
        self.origin = observation_clock()
        self.last_snapshot = {}
        self.process = None
        self.result_state_reader = lambda: "UNKNOWN"
        self.data = {
            "monitoring_verified": False,
            "kernel_enforced": False,
            "limit_bytes": plan.ram_bytes,
            "poll_seconds": plan.memory_poll_seconds,
            "peak_tree_rss_bytes": None,
            "peak_tree_swap_bytes": None,
            "peak_tree_rss_plus_swap_bytes": None,
            "samples": 0,
            "runner_state": "CREATED",
        }

    def create(self) -> None:
        if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
            raise ValueError("PERSONAL_PIDFD_UNAVAILABLE")
        fd = os.pidfd_open(os.getpid())
        os.close(fd)
        available, swap = system_memory()
        self.data.update(
            mem_available_before_bytes=available,
            mem_available_last_bytes=available,
            host_swap_used_before_bytes=swap,
        )
        if available < self.plan.ram_bytes + self.plan.reserve_headroom_bytes:
            self.data["termination_reason"] = "HOST_MEMORY_PRESSURE"
            raise ValueError("PERSONAL_MEMORY_HEADROOM_INSUFFICIENT")

    def attach(self, pid: int) -> None:
        table = process_table()
        if pid not in table or table[pid]["group"] != pid:
            raise ValueError("PERSONAL_PROCESS_IDENTITY_UNVERIFIED")
        self.root_pid = pid
        self.identities[pid] = table[pid]["start"]
        self.sample()
        self.verified = True
        self.data["monitoring_verified"] = True
        self.set_state("RUNNING")

    def exited_identity(self, pid: int, start: int) -> bool:
        """Accept missing memory only with positive exit/identity evidence, never on access errors."""
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            current = process_table().get(pid)
            if current is None:
                return True
            if current["start"] != start:
                raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED") from None
            return False  # A zombie leader can still have live threads.
        try:
            current = process_table().get(pid)
            if current is not None and current["start"] != start:
                raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            return any(flags & select.POLLIN for _, flags in poller.poll(0))
        finally:
            os.close(fd)

    def members(self) -> dict[int, dict[str, int | bool]]:
        table = process_table()
        selected = {
            pid
            for pid, start in self.identities.items()
            if pid in table and table[pid]["start"] == start
        }
        # Include inherited process-group members even after normal reparenting.
        if self.root_pid is not None:
            root_start = self.identities[self.root_pid]
            if self.root_pid in table and table[self.root_pid]["start"] != root_start:
                raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
            selected.update(
                pid
                for pid, node in table.items()
                if node["group"] == self.root_pid and node["start"] >= root_start
            )
        while True:
            children = {pid for pid, node in table.items() if node["parent"] in selected}
            if children <= selected:
                break
            selected.update(children)
        for pid in selected:
            if pid in self.identities and self.identities[pid] != table[pid]["start"]:
                raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
            self.identities[pid] = table[pid]["start"]
        return {pid: table[pid] for pid in selected}

    def sample(self) -> None:
        rss = swap = 0
        self.sampling_pid = None
        for pid, node in self.members().items():
            expected_start = self.identities[pid]
            if node["zombie"] and self.exited_identity(pid, expected_start):
                continue
            self.sampling_pid = pid
            window_start = (observation_clock() - self.origin) * 1000
            self.last_snapshot = {
                "pid": pid,
                "tgid": pid,
                "starttime": expected_start,
                "window_started_ms": window_start,
            }
            try:
                status = dict(
                    line.split(":", 1)
                    for line in Path(f"/proc/{pid}/status").read_text().splitlines()
                )
                self.last_snapshot = {
                    "pid": pid,
                    "tgid": int(status.get("Tgid", str(pid))),
                    "starttime": expected_start,
                    "leader_state": str(node.get("state", "Z" if node["zombie"] else "R")),
                    "threads": int(status.get("Threads", "1")),
                    "rss_present": "VmRSS" in status,
                    "swap_present": "VmSwap" in status,
                    "status_state": status.get("State", "").strip()[:1] or None,
                    "window_started_ms": window_start,
                }
                # Recheck identity after reading memory; PID reuse is not a sample.
                after = process_table().get(pid)
                if after is None:
                    continue
                if after["start"] != expected_start:
                    raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
                if "VmRSS" not in status or "VmSwap" not in status:
                    self.last_snapshot["stat_state_after"] = str(
                        after.get("state", "Z" if after["zombie"] else "R")
                    )
                    self.last_snapshot["popen_before"] = (
                        self.process.returncode if self.process else None
                    )
                    self.last_snapshot["result_state"] = self.result_state_reader()
                    self.last_snapshot["parent_result_validated"] = False
                    cleanup = self.data.get("cleanup", {})
                    self.last_snapshot["termination_signals_before"] = cleanup.get(
                        "term_signals", 0
                    ) + cleanup.get("kill_signals", 0)
                    exited = self.exited_identity(pid, expected_start)
                    self.last_snapshot["pidfd_before"] = exited
                    current = process_table().get(pid)
                    if current is not None and current["start"] != expected_start:
                        raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
                    if exited:
                        self.data["exit_race_confirmed"] = True
                        self.trace("EXIT_CONFIRMED", pid=pid, pidfd_exited=True)
                        continue
                    if "Tgid" not in status:
                        raise ValueError("PERSONAL_LIVE_MEMORY_FIELDS_MISSING")
                    status, evidence = group_memory(pid, expected_start, status, self.last_snapshot)
                    if not status:
                        # Kernel PF_EXITING/Z/X evidence for every remaining TID,
                        # not absence of memory or eventual exit0, permits waiting
                        # within the SAME Host deadline. No result is accepted here.
                        self.last_snapshot.update(evidence)
                        self.last_snapshot["pidfd_after"] = self.exited_identity(
                            pid, expected_start
                        )
                        if self.process is not None:
                            self.last_snapshot["popen_after"] = self.process.poll()
                        self.last_snapshot["window_ended_ms"] = (
                            observation_clock() - self.origin
                        ) * 1000
                        self.trace("EXIT_TRANSITION_PENDING", **self.last_snapshot)
                        continue
                    self.trace(
                        "LEADER_ZOMBIE_THREADS_ALIVE" if after["zombie"] else "RUNNING_OBSERVED",
                        **evidence,
                        pidfd_exited=False,
                    )
                else:
                    self.trace(
                        "RUNNING_OBSERVED",
                        pid=pid,
                        tgid=pid,
                        starttime=expected_start,
                        leader_state=str(after.get("state", "R")),
                        threads=int(status.get("Threads", "1")),
                        rss_present=True,
                        swap_present=True,
                    )
                memory = [int(status[k].split()[0]) * 1024 for k in ("VmRSS", "VmSwap")]
                if min(memory) < 0:
                    raise ValueError("PERSONAL_MEMORY_SAMPLE_INVALID")
                rss += memory[0]
                swap += memory[1]
                if pid == self.root_pid:
                    self.root_memory_observed = True
            except (FileNotFoundError, ProcessLookupError):
                if not self.exited_identity(pid, expected_start):
                    raise ValueError("PERSONAL_LIVE_MEMORY_UNREADABLE") from None
        available, host_swap = system_memory()
        self.data.update(
            peak_tree_rss_bytes=max(rss, self.data["peak_tree_rss_bytes"] or 0),
            peak_tree_swap_bytes=max(swap, self.data["peak_tree_swap_bytes"] or 0),
            peak_tree_rss_plus_swap_bytes=max(
                rss + swap, self.data["peak_tree_rss_plus_swap_bytes"] or 0
            ),
            mem_available_last_bytes=available,
            host_swap_used_after_bytes=host_swap,
            host_swap_delta_bytes=host_swap - self.data["host_swap_used_before_bytes"],
            samples=self.data["samples"] + 1,
        )
        if rss + swap > self.plan.ram_bytes:
            self.data["termination_reason"] = "RSS_THRESHOLD_EXCEEDED"
        elif available < self.plan.reserve_headroom_bytes:
            self.data["termination_reason"] = "HOST_MEMORY_PRESSURE"

    def trace(self, state: str, **evidence) -> None:
        events = self.data.setdefault("process_events", [])
        # Retain first transitions and the latest observation, not an unbounded log.
        event = {
            "state": state,
            "elapsed_ms": (observation_clock() - self.origin) * 1000,
            **evidence,
        }
        if (
            events
            and events[-1].get("state") == state
            and events[-1].get("pid") == evidence.get("pid")
        ):
            events[-1] = {**events[-1], **event}
        elif len(events) < 64:
            events.append(event)
        else:
            events[-1] = event

    def set_state(self, state: str) -> None:
        """One process state; legacy observation labels are serialization projections."""
        self.data["runner_state"] = state
        legacy = {
            "RUNNING": ("MONITORING_ACTIVE", "RUNNING_OBSERVED"),
            "COMPLETED": ("PROCESS_EXITED", "EXITED_CLEANLY"),
            "FAILED": ("PROCESS_EXITED", "EXITED_WITH_ERROR"),
            "TIMEOUT": ("TIMEOUT_TERMINATED", "EXITED_AFTER_TIMEOUT"),
            "MEMORY_EXCEEDED": ("MONITORING_ACTIVE", "MEMORY_LIMIT_EXCEEDED"),
            "OBSERVATION_FAILED": ("OBSERVATION_FAILED", "OBSERVATION_FAILED_WHILE_RUNNING"),
        }
        trace_state = {
            "COMPLETED": "EXIT_CONFIRMED",
            "FAILED": "EXIT_CONFIRMED",
            "RUNNING": "RUNNING_OBSERVED",
            "TIMEOUT": "TIMEOUT_TERMINATED",
            "MEMORY_EXCEEDED": "MEMORY_LIMIT_EXCEEDED",
            "OBSERVATION_FAILED": "OBSERVATION_FAILED_WHILE_RUNNING",
        }.get(state)
        if trace_state:
            self.trace(trace_state, pid=self.root_pid)
        if state in legacy:
            self.data["monitoring_status"], self.data["lifecycle_status"] = legacy[state]

    def record_failure(self, error: Exception) -> None:
        if self.data.get("observation_error") is not None:
            return  # Preserve the first failure window; later exit is not new evidence for it.
        self.data["termination_reason"] = (
            self.data.get("termination_reason") or "OBSERVATION_FAILED"
        )
        self.data["monitoring_verified"] = False
        self.set_state("OBSERVATION_FAILED")
        self.last_snapshot["window_ended_ms"] = (observation_clock() - self.origin) * 1000
        if self.process is not None:
            self.last_snapshot["popen_after"] = self.process.poll()
        self.trace("OBSERVATION_FAILED_WHILE_RUNNING", **self.last_snapshot)
        self.data["observation_error"] = (
            "PROC_ACCESS_DENIED"
            if isinstance(error, PermissionError)
            else {
                "PERSONAL_PROCESS_IDENTITY_CHANGED": "PROCESS_IDENTITY_CHANGED",
                "PERSONAL_LIVE_MEMORY_FIELDS_MISSING": "MEMORY_FIELDS_MISSING",
                "PERSONAL_LIVE_MEMORY_UNREADABLE": "INVALID_SAMPLE",
            }.get(str(error), "UNKNOWN")
        )
        if str(error) == "PERSONAL_PROCESS_IDENTITY_CHANGED":
            self.data["monitoring_status"] = self.data["lifecycle_status"] = "PID_IDENTITY_CHANGED"
            self.trace("PID_IDENTITY_CHANGED", pid=self.sampling_pid)

    def finish(self, process) -> dict[str, int]:
        # The owned Popen status is the sole exit authority. No final memory read
        # and no new pidfd for a reaped PID. Cleanup still checks all identities.
        node = process_table().get(self.root_pid)
        if process.pid != self.root_pid or (
            node is not None and node["start"] != self.identities[self.root_pid]
        ):
            raise ValueError("PERSONAL_PROCESS_IDENTITY_CHANGED")
        if not self.root_memory_observed or not self.data["samples"]:
            raise ValueError("PERSONAL_PROCESS_EXIT_UNVERIFIED")
        if not self.data["monitoring_verified"] or self.data.get("termination_reason"):
            raise ValueError("PERSONAL_PROCESS_OBSERVATION_UNVERIFIED")
        self.set_state("COMPLETED" if process.returncode == 0 else "FAILED")
        self.trace("EXIT_CONFIRMED", pid=process.pid, popen_exit_code=process.returncode)
        return {"container_exit_code": process.returncode}

    def wait(self, process, timeout: float) -> dict[str, int | bool]:
        # Kept for API compatibility; lifecycle/deadline ownership is in the runner.
        from .personal_worker import wait_personal_process

        return wait_personal_process(process, self, timeout)

    def kill(self) -> None:
        # Compatibility entry point; termination belongs to the Personal runner.
        from .personal_worker import signal_personal_members

        signal_personal_members(self, signal.SIGKILL)

    def cleanup(self, *, deadline: float | None = None) -> bool:
        deadline = time.monotonic() + 5 if deadline is None else deadline
        try:
            if self.root_pid is None:
                return True
            while any(
                pid != self.root_pid or not self.owned_child_reaped for pid in self.members()
            ):
                if time.monotonic() >= deadline:
                    self.trace("CLEANUP_FAILED", pid=self.root_pid)
                    return False
                time.sleep(0.01)
            # A new system sample records host swap after termination. No inference
            # that this process caused a host-wide swap delta is made.
            available, swap = system_memory()
            self.data.update(
                mem_available_last_bytes=available,
                host_swap_used_after_bytes=swap,
                host_swap_delta_bytes=swap - self.data["host_swap_used_before_bytes"],
            )
            return True
        except (OSError, ValueError, KeyError, AttributeError):
            self.trace("CLEANUP_FAILED", pid=self.root_pid)
            return False

    def observation(self) -> dict[str, int | float | str | bool | None]:
        return dict(self.data)
