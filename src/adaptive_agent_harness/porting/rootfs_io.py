"""Bounded monotonic operation evidence; activity is never a success verdict."""

import hashlib
import json
import math
import os
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any, BinaryIO

ROOTFS_IO_CONTRACT = {
    "maximum_bytes": 256 * 1024**2,
    "maximum_events": 1000000,
    "clock": "HOST_MONOTONIC",
    "p95": "NEAREST_RANK",
    "durations_are_inclusive": True,
    "success_is_not_inferred": True,
}


class RootfsIO:
    def __init__(
        self, fd: int, *, seed: str, clock: Callable[[], float] = time.monotonic, control=None
    ) -> None:
        self.fd, self.clock, self.head = fd, clock, seed
        self.sequence = self.bytes = 0
        self.durations: dict[str, list[float]] = {}
        self.failed: dict[str, int] = {}
        self.frozen = False
        self.control = control

    def emit(self, payload: dict) -> None:
        self.sequence += 1
        row = {"sequence": self.sequence, "previous": self.head, "payload": payload}
        raw = json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
        self.head = hashlib.sha256(raw).hexdigest()
        body = json.dumps({**row, "sha256": self.head}, separators=(",", ":")).encode() + b"\n"
        self.bytes += len(body)
        if (
            self.bytes > ROOTFS_IO_CONTRACT["maximum_bytes"]
            or self.sequence > ROOTFS_IO_CONTRACT["maximum_events"]
        ):
            raise ValueError("ROOTFS_IO_EVIDENCE_LIMIT")
        view = memoryview(body)
        while view:
            written = os.write(self.fd, view)
            if written <= 0:
                raise ValueError("ROOTFS_IO_EVIDENCE_WRITE")
            view = view[written:]

    @contextmanager
    def span(self, operation: str, target: str = "") -> Iterator[None]:
        if self.frozen:
            yield
            return
        start = self.clock()
        token = self.sequence + 1
        if self.control is not None:
            self.control.io_start(token, operation, target, start)
        self.emit(
            {
                "kind": "START",
                "id": token,
                "operation": operation,
                "target": target,
                "monotonic": start,
            }
        )
        status = "OK"
        failure = None
        try:
            yield
        except BaseException as error:
            failure = error
            status = "ERROR"
            self.failed[operation] = self.failed.get(operation, 0) + 1
            raise
        finally:
            end = self.clock()
            self.durations.setdefault(operation, []).append(end - start)
            self.emit(
                {
                    "kind": "END",
                    "id": token,
                    "operation": operation,
                    "target": target,
                    "monotonic": end,
                    "seconds": end - start,
                    "status": status,
                }
            )
            if self.control is not None:
                self.control.io_end(token, status, failure=failure)

    def summary(self) -> dict:
        return {
            "scope": "OPERATION_TIMING_NOT_PROGRESS_OR_ROOTFS_SUCCESS",
            "events": self.sequence,
            "bytes": self.bytes,
            "tail": self.head,
            "operations": {
                name: {
                    "count": len(values),
                    "max_seconds": max(values),
                    "p95_seconds": sorted(values)[math.ceil(len(values) * 0.95) - 1],
                    "failed": self.failed.get(name, 0),
                }
                for name, values in self.durations.items()
            },
        }


def operation(
    diagnostics: RootfsIO | None, name: str, target: str = ""
) -> AbstractContextManager[None]:
    return nullcontext() if diagnostics is None else diagnostics.span(name, target)


class TimedReader:
    def __init__(
        self, stream: BinaryIO, diagnostics: RootfsIO | None, name: str, target: str
    ) -> None:
        self.stream, self.diagnostics, self.name, self.target = stream, diagnostics, name, target

    def read(self, size: int = -1) -> bytes:
        with operation(self.diagnostics, self.name, self.target):
            return self.stream.read(size)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.stream, name)


class TimedAudit:
    def __init__(self, writer: Any, diagnostics: RootfsIO | None) -> None:
        self.writer, self.diagnostics = writer, diagnostics

    def __call__(self, rows: list[dict]) -> dict:
        with operation(self.diagnostics, "Audit Commit"):
            return self.writer(rows)

    def finish_storage(self) -> dict:
        with operation(self.diagnostics, "Checkpoint"):
            return self.writer.finish_storage()


def correlate_io(path: Path, seed: str, observer_records: list[dict]) -> dict:
    """Read-only correlation of independently chained evidence on one host clock."""
    from bisect import bisect_left, bisect_right

    def verify(row, sequence, head):
        body = {k: row[k] for k in ("sequence", "previous", "payload")}
        calculated = hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if row["sequence"] != sequence or row["previous"] != head or row["sha256"] != calculated:
            raise ValueError("ROOTFS_DIAGNOSTIC_CHAIN")
        return calculated

    head = seed
    times = []
    for sequence, row in enumerate(observer_records, 1):
        head = verify(row, sequence, head)
        payload = row["payload"]
        if payload["kind"] == "SAMPLE":
            stamp = payload["monotonic"]
            if times and stamp <= times[-1]:
                raise ValueError("ROOTFS_DIAGNOSTIC_OBSERVER_TIME")
            times.append(stamp)
    pending, durations, long_operations = {}, {}, []
    head, last, total = seed, float("-inf"), 0
    with path.open("rb") as file:
        for sequence, line in enumerate(file, 1):
            total += len(line)
            if (
                total > ROOTFS_IO_CONTRACT["maximum_bytes"]
                or sequence > ROOTFS_IO_CONTRACT["maximum_events"]
                or len(line) > 65536
            ):
                raise ValueError("ROOTFS_DIAGNOSTIC_SIZE")
            row = json.loads(line)
            head = verify(row, sequence, head)
            data = row["payload"]
            stamp = data["monotonic"]
            if not math.isfinite(stamp) or stamp < last:
                raise ValueError("ROOTFS_DIAGNOSTIC_TIME")
            last = stamp
            if data["kind"] == "STATE":
                if data["state"] not in {"RUNNING", "PAUSING", "PAUSED", "HALTED"}:
                    raise ValueError("ROOTFS_DIAGNOSTIC_STATE")
                continue
            key = data["id"]
            if data["kind"] == "START":
                if key in pending or key != sequence:
                    raise ValueError("ROOTFS_DIAGNOSTIC_START")
                pending[key] = data
            elif data["kind"] == "END":
                if key not in pending:
                    raise ValueError("ROOTFS_DIAGNOSTIC_END_WITHOUT_START")
                start = pending.pop(key)
                if (data["operation"], data["target"]) != (start["operation"], start["target"]):
                    raise ValueError("ROOTFS_DIAGNOSTIC_OPERATION")
                duration = stamp - start["monotonic"]
                if abs(duration - data["seconds"]) > 1e-9 or duration < 0:
                    raise ValueError("ROOTFS_DIAGNOSTIC_DURATION")
                durations.setdefault(data["operation"], []).append(duration)
                if duration >= 3:
                    left, right = bisect_left(times, start["monotonic"]), bisect_right(times, stamp)
                    observed = times[left:right]
                    edges = [start["monotonic"], *observed, stamp]
                    long_operations.append(
                        {
                            **data,
                            "start": start["monotonic"],
                            "independent_samples_during_operation": len(observed),
                            "maximum_unsampled_segment_seconds": max(
                                b - a for a, b in zip(edges, edges[1:], strict=False)
                            ),
                            "heartbeat_is_not_progress": True,
                        }
                    )
            else:
                raise ValueError("ROOTFS_DIAGNOSTIC_KIND")
    required = [
        "Archive Read",
        "Decompression",
        "File Write",
        "fsync",
        "Directory Sync",
        "SHA-256",
        "Manifest Update",
        "Checkpoint",
        "Audit Commit",
    ]
    return {
        "scope": "OFFLINE_IO_AND_OBSERVER_TIME_CORRELATION_ONLY",
        "operations": {
            name: {
                "count": len(durations.get(name, [])),
                "max_seconds": max(durations[name]) if name in durations else None,
                "p95_seconds": sorted(durations[name])[math.ceil(len(durations[name]) * 0.95) - 1]
                if name in durations
                else None,
            }
            for name in sorted(set(required) | set(durations))
        },
        "observer_maximum_gap_seconds": max(
            (b - a for a, b in zip(times, times[1:], strict=False)), default=None
        ),
        "long_operations": long_operations,
        "unfinished_operations": list(pending.values()),
        "rootfs_progress_or_integrity_verified": False,
    }


class PayloadIOWatch:
    """Supervisor-side journal validation and finite I/O leases; heartbeat is not progress.

    Trusted reviewed instrumentation produces events. Same-UID total journal rewrite
    is outside the local chain threat model; no event alone establishes success.
    """

    def __init__(
        self,
        path: Path,
        seed: str,
        *,
        maximum_io_seconds=30,
        maximum_pause_seconds=60,
        clock=time.monotonic,
    ):
        self.clock = clock
        self.path, self.head = path, seed
        self.maximum_io, self.maximum_pause = maximum_io_seconds, maximum_pause_seconds
        self.offset = self.sequence = 0
        self.buffer = b""
        self.stack = []
        self.phase = "RUNNING"
        self.phase_since = self.last_event = None
        self.inode = None
        self.first_seen = self.last_stamp = None
        self.state = "RUNNING"
        self.transitions = []
        self.kernel_wait_anchor = None

    def check(self, now: float, worker: dict, *, finalizing=False, coverage=None) -> None:
        try:
            now = max(now, self.clock())
            if worker["state"] in {"T", "t", "Z", "X", "x"}:
                raise ValueError("PAYLOAD_WORKER_STOPPED_OR_EXITED")
            if self.path.is_symlink():
                raise ValueError("PAYLOAD_IO_JOURNAL_OWNER")
            if not self.path.exists():
                if self.inode is not None:
                    raise ValueError("PAYLOAD_IO_JOURNAL_REMOVED")
                return  # Existing bootstrap/Observer/session deadlines still apply.
            info = self.path.lstat()
            import stat

            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                raise ValueError("PAYLOAD_IO_JOURNAL_OWNER")
            identity = (info.st_dev, info.st_ino)
            if self.inode is not None and identity != self.inode:
                raise ValueError("PAYLOAD_IO_JOURNAL_REPLACED")
            self.inode = identity
            if self.first_seen is None:
                self.first_seen = now
            if info.st_size < self.offset or info.st_size > ROOTFS_IO_CONTRACT["maximum_bytes"]:
                raise ValueError("PAYLOAD_IO_JOURNAL_SIZE")
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as file:
                opened = os.fstat(file.fileno())
                if (opened.st_dev, opened.st_ino) != identity or opened.st_nlink != 1:
                    raise ValueError("PAYLOAD_IO_JOURNAL_REPLACED")
                file.seek(self.offset)
                data = file.read(min(2 * 1024**2, info.st_size - self.offset))
            self.offset += len(data)
            self.buffer += data
            while b"\n" in self.buffer:
                line, self.buffer = self.buffer.split(b"\n", 1)
                row = json.loads(line)
                body = {k: row[k] for k in ("sequence", "previous", "payload")}
                digest = hashlib.sha256(
                    json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                event = row["payload"]
                stamp = event["monotonic"]
                if (
                    row["sequence"] != self.sequence + 1
                    or row["previous"] != self.head
                    or row["sha256"] != digest
                ):
                    raise ValueError("PAYLOAD_IO_JOURNAL_CHAIN")
                if (
                    not math.isfinite(stamp)
                    or stamp > self.clock() + 0.05
                    or (self.last_stamp is not None and stamp < self.last_stamp)
                ):
                    raise ValueError("PAYLOAD_IO_JOURNAL_TIME")
                self.sequence, self.head = row["sequence"], digest
                previous_event = self.last_event
                self.last_stamp = self.last_event = stamp
                if event["kind"] == "START":
                    if event["id"] != self.sequence:
                        raise ValueError("PAYLOAD_IO_TOKEN")
                    self.stack.append(event)
                elif event["kind"] == "END":
                    if not self.stack or any(
                        event[k] != self.stack[-1][k] for k in ("id", "operation", "target")
                    ):
                        raise ValueError("PAYLOAD_IO_TOKEN")
                    started = self.stack.pop()
                    duration = stamp - started["monotonic"]
                    if duration < 0 or abs(duration - event["seconds"]) > 1e-6:
                        raise ValueError("PAYLOAD_IO_DURATION")
                    if duration > self.maximum_io:
                        raise TimeoutError("PAYLOAD_IO_OPERATION_DEADLINE")
                elif event["kind"] == "STATE":
                    state = event["state"]
                    if state not in {"PAUSING", "PAUSED", "RUNNING", "HALTED"}:
                        raise ValueError("PAYLOAD_IO_STATE")
                    # Repeated Worker heartbeats cannot renew an idle/pause lease.
                    if state == self.phase:
                        self.last_event = previous_event
                    elif state == "PAUSED" and self.phase == "PAUSING":
                        self.phase = state
                    else:
                        self.phase, self.phase_since = state, stamp
                else:
                    raise ValueError("PAYLOAD_IO_EVENT_KIND")
            if len(self.buffer) > 65536:
                raise ValueError("PAYLOAD_IO_PARTIAL_EVENT_LIMIT")
            if self.stack:
                state = (
                    "CHECKPOINTING"
                    if self.stack[-1]["operation"]
                    in {"Checkpoint", "Audit Commit", "Independent Restore"}
                    else "IO_IN_PROGRESS"
                )
                if now - self.stack[0]["monotonic"] > self.maximum_io:
                    raise TimeoutError("PAYLOAD_IO_OPERATION_DEADLINE")
            elif self.phase in {"PAUSING", "PAUSED"}:
                state = "PAUSED"
                if now - self.phase_since >= self.maximum_pause:
                    raise TimeoutError("PAYLOAD_RESOURCE_PAUSE_BUDGET")
            elif self.phase == "HALTED":
                state = "HALTED"
                if now - self.phase_since > 5:
                    raise TimeoutError("PAYLOAD_FAILURE_UNWIND_DEADLINE")
            elif finalizing:
                # Only the Supervisor can attest the separately verified,
                # deadline-bound Observer shutdown handoff. No Worker STATE
                # event can select this branch or renew its external deadline.
                state = "CHECKPOINTING"
            else:
                state = "RUNNING"
                anchor = self.last_event if self.last_event is not None else self.first_seen
                if now - anchor > 3:
                    # Only independently measured, continuous resource coverage
                    # plus an OS-observed D state can distinguish bounded kernel
                    # wait from journal silence. This proves no disk root cause.
                    if coverage is not None and (
                        worker["state"] == "D" or self.kernel_wait_anchor == anchor
                    ):
                        coverage(anchor, now)
                        self.kernel_wait_anchor = anchor
                        if now - anchor > self.maximum_io:
                            raise TimeoutError("PAYLOAD_KERNEL_WAIT_DEADLINE")
                        state = "IO_WAIT" if worker["state"] == "D" else "OBSERVATION_DELAY"
                    else:
                        raise ValueError("PAYLOAD_WORKER_UNRESPONSIVE")
            if state != self.state:
                self.transitions.append({"at": now, "state": state, "sequence": self.sequence})
                self.state = state
        except BaseException as error:
            self.state = "UNRESPONSIVE" if "WORKER" in str(error) else "HALTED"
            self.transitions.append({"at": now, "state": self.state, "reason": str(error)})
            raise

    def snapshot(self):
        return {
            "state": self.state,
            "transitions": self.transitions,
            "sequence": self.sequence,
            "heartbeat_is_not_progress": True,
            "maximum_io_seconds": self.maximum_io,
        }
