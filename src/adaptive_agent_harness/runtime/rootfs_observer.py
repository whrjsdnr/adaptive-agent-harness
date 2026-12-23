"""Pre-limit independent pressure observer for the existing RootFS controller.

Heartbeats attest observation, never writer progress. No archive or guest code is
opened here. A pidfd restricts emergency SIGTERM to the bootstrap parent.
"""

import hashlib
import json
import os
import select
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field

from adaptive_agent_harness.contracts.base import SHA256
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BridgeDirectABIWatchdogPolicy,
    BuildHostSample,
)
from adaptive_agent_harness.porting.rootfs_io import ROOTFS_IO_CONTRACT
from adaptive_agent_harness.runtime.buildkit_observation import BuildPressureGuard
from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler
from adaptive_agent_harness.runtime.buildx_session import observe_owned_process

OBSERVER_CONTRACT = {
    "protocol": "ROOTFS_INDEPENDENT_HOST_OBSERVER_V1",
    "interval_seconds": 0.5,
    "maximum_gap_seconds": 3,
    "maximum_records": 4000,
    "maximum_bytes": 32 * 1024**2,
    "process_roles": ["MATERIALIZER", "RESTORER", "OBSERVER"],
    "no_post_limit_forks": True,
    "heartbeat_is_not_progress": True,
    "termination_signals": ["SIGTERM", "SIGCONT_ONLY_IF_OWNED_PARENT_STOPPED"],
    "io_diagnostics": ROOTFS_IO_CONTRACT,
}


def identity(pid: int, *, include_io=True) -> dict:
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    status = dict(
        line.split(":", 1)
        for line in Path(f"/proc/{pid}/status").read_text().splitlines()
        if ":" in line
    )
    return {
        "pid": pid,
        "ppid": int(fields[1]),
        "starttime": int(fields[19]),
        "uid": int(status["Uid"].split()[0]),
        "state": fields[0],
        "rss": status.get("VmRSS", "").strip(),
        "swap": status.get("VmSwap", "").strip(),
        "hwm": status.get("VmHWM", "").strip(),
        "io": Path(f"/proc/{pid}/io").read_text() if include_io and fields[0] != "Z" else None,
    }


def same_identity(a: dict, b: dict) -> bool:
    return all(a[k] == b[k] for k in ("pid", "starttime", "uid"))


def process_diagnostics(expected: dict, *, proc=Path("/proc")) -> dict:
    """Read only an attested owned PID. Missing kernel evidence is never synthesized."""
    before = identity(expected["pid"], include_io=False)
    if not same_identity(before, expected) or before["uid"] != os.getuid():
        raise ValueError("PAYLOAD_DIAGNOSTIC_PID_IDENTITY")
    root = proc / str(expected["pid"])
    evidence = {"identity": before, "monotonic": time.monotonic(), "errors": {}}
    for name in ("status", "wchan", "io", "schedstat", "syscall"):
        try:
            with (root / name).open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError("PAYLOAD_PROC_EVIDENCE_SIZE")
            value = raw.decode().strip()
            if name == "status":
                fields = dict(line.split(":", 1) for line in value.splitlines() if ":" in line)
                value = {
                    k: fields.get(k, "").strip()
                    for k in (
                        "State",
                        "PPid",
                        "Uid",
                        "Gid",
                        "VmRSS",
                        "VmSwap",
                        "Threads",
                        "SigPnd",
                        "ShdPnd",
                    )
                }
            evidence[name] = value
        except (OSError, ValueError) as error:
            evidence[name] = None
            evidence["errors"][name] = type(error).__name__
    try:
        tasks = sorted(int(p.name) for p in (root / "task").iterdir())
        if len(tasks) > 128:
            raise ValueError("PAYLOAD_PROC_TASK_EVIDENCE_LIMIT")
        evidence["tasks"] = tasks
    except (OSError, ValueError) as error:
        evidence["tasks"] = None
        evidence["errors"]["tasks"] = type(error).__name__
    if not same_identity(identity(expected["pid"], include_io=False), before):
        raise ValueError("PAYLOAD_DIAGNOSTIC_PID_REUSED")
    evidence["wait_cause"] = "UNKNOWN_KERNEL_WAIT_NOT_DISK_ATTRIBUTION"
    return evidence


def require_sample_coverage(stamps: list[float], start: float, end: float) -> None:
    """Same three-second bound for real samples; never interpolate a missing interval."""
    import math

    if (
        not start < end
        or any(not math.isfinite(stamp) for stamp in stamps)
        or any(b < a for a, b in zip(stamps, stamps[1:], strict=False))
    ):
        raise ValueError("PAYLOAD_IO_COVERAGE_CLOCK")
    before = [stamp for stamp in stamps if stamp <= start]
    if not before or start - before[-1] > 3 or not stamps or end - stamps[-1] > 3:
        raise ValueError("PAYLOAD_IO_COVERAGE_MISSING")
    covered = [stamp for stamp in stamps if before[-1] <= stamp <= end]
    if any(b - a > 3 for a, b in zip(covered, covered[1:], strict=False)):
        raise ValueError("PAYLOAD_IO_COVERAGE_GAP")


def storage_diagnostics(path: Path) -> dict:
    """Current host evidence only; never attribute a historical D state from this sample."""
    result = {
        "monotonic": time.monotonic(),
        "path": str(path.absolute()),
        "historical_attribution": False,
    }
    stats = os.statvfs(path)
    result.update(free_bytes=stats.f_bavail * stats.f_frsize, free_inodes=stats.f_favail)
    matches = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = line.split()
        mount = fields[4].replace("\\040", " ").replace("\\134", "\\")
        if path.absolute().is_relative_to(mount):
            matches.append((len(mount), line))
    result["mountinfo"] = max(matches)[1] if matches else None
    for name, target in (
        ("host_io_psi", "/proc/pressure/io"),
        ("kernel", "/proc/sys/kernel/osrelease"),
    ):
        try:
            result[name] = Path(target).read_text().strip()
        except OSError as error:
            result[name] = None
            result[name + "_error"] = type(error).__name__
    return result


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sequence: int = Field(gt=0, strict=True)
    previous: SHA256
    payload: dict
    sha256: SHA256


def packet(sequence: int, previous: str, payload: dict) -> dict:
    row = {"sequence": sequence, "previous": previous, "payload": payload}
    digest = hashlib.sha256(
        json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {**row, "sha256": digest}


class Journal:
    def __init__(self, fd: int, seed: str) -> None:
        self.fd, self.head, self.sequence, self.bytes = fd, seed, 0, 0

    def emit(self, payload: dict) -> None:
        row = packet(self.sequence + 1, self.head, payload)
        body = json.dumps(row, separators=(",", ":")).encode() + b"\n"
        self.bytes += len(body)
        if self.sequence >= 4000 or self.bytes > 32 * 1024**2:
            raise ValueError("ROOTFS_OBSERVER_EVIDENCE_LIMIT")
        view = memoryview(body)
        while view:
            count = os.write(self.fd, view)
            if count <= 0:
                raise ValueError("ROOTFS_OBSERVER_EVIDENCE_WRITE")
            view = view[count:]
        self.sequence, self.head = row["sequence"], row["sha256"]


def observer_worker(
    root: Path, scope: dict, review_sha: str, apply_limits: Callable[[dict], dict]
) -> None:
    fd = int(os.environ["AAH_ROOTFS_OBSERVER_FD"])
    control = int(os.environ["AAH_ROOTFS_OBSERVER_CONTROL_FD"])
    restorer_pid = int(os.environ["AAH_ROOTFS_RESTORER_PID"])
    parent = identity(os.getppid())
    restorer = identity(restorer_pid)
    preflight = BuildHostSample.model_validate_json(os.environ["AAH_ROOTFS_PREFLIGHT_BASELINE"])
    if (preflight.observer_pid, preflight.observer_starttime) != (
        parent["pid"],
        parent["starttime"],
    ):
        raise ValueError("ROOTFS_OBSERVER_BASELINE_OWNER")
    if parent["uid"] != os.getuid() or restorer["uid"] != os.getuid():
        raise ValueError("ROOTFS_OBSERVER_OWNER")
    # No fallback to a numeric-PID kill which could target a reused PID.
    parent_fd = os.pidfd_open(parent["pid"])
    journal = Journal(fd, review_sha)
    limits = apply_limits(scope["resources"])
    me = identity(os.getpid())
    policy = BridgeDirectABIWatchdogPolicy.model_validate(scope["host_policy"])
    sampler = LinuxBuildHostSampler((root,), observe_oom=True)
    guard = BuildPressureGuard(policy)
    if scope.get("resource_policy") is not None:
        from adaptive_agent_harness.runtime.payload_pressure_policy import pressure_guard_for_scope

        guard = pressure_guard_for_scope(policy, scope)
    baseline = sampler.sample()
    # Preserve the preflight OOM/Swap baseline across the observer identity handoff.
    # Only the observer PID changes; counters are never reset at SESSION_OPEN.
    baseline = baseline.model_copy(
        update={
            "oom_kill_count": preflight.oom_kill_count,
            "swap_used_bytes": preflight.swap_used_bytes,
        }
    )
    last = baseline.monotonic_seconds
    deadline = float(os.environ["AAH_ROOTFS_OBSERVER_DEADLINE"])
    if not time.monotonic() < deadline <= time.monotonic() + scope["maximum_seconds"]:
        raise ValueError("ROOTFS_OBSERVER_DEADLINE")
    allow_restorer_exit = False
    observation_stamps = [last]
    io_watch = None
    supervisor = None
    if scope.get("resource_policy", {}).get("independent_io_observation"):
        from adaptive_agent_harness.contracts.base import content_hash
        from adaptive_agent_harness.harness._utils import read_regular
        from adaptive_agent_harness.porting.rootfs_io import PayloadIOWatch

        raw, _ = read_regular(root, "supervision/owner.json", 16384, reject_hardlinks=True)
        owner = json.loads(raw)
        supervisor = identity(parent["ppid"])
        if owner["review_sha256"] != review_sha or not same_identity(supervisor, owner["identity"]):
            raise ValueError("PAYLOAD_OBSERVER_SUPERVISOR_BINDING")
        io_watch = PayloadIOWatch(
            Path(scope["execution_root"]) / "payload-checkpoints/io-events.jsonl",
            content_hash(scope["recovery"]),
            maximum_io_seconds=scope["resource_policy"]["maximum_io_seconds"],
            maximum_pause_seconds=scope["resource_policy"]["maximum_pause_seconds"],
        )
    journal.emit(
        {
            "kind": "READY",
            "identity": me,
            "parent": parent,
            "restorer": restorer,
            "supervisor": supervisor,
            "limits": limits,
            "preflight_baseline": preflight.model_dump(mode="json"),
            "deadline": deadline,
            "monotonic": last,
        }
    )
    try:
        while True:
            # Process stop/role handoff before checking an intentionally exiting restorer.
            if select.select([control], [], [], 0)[0]:
                commands = os.read(control, 32)
                if not commands or any(c not in b"RS" for c in commands):
                    raise ValueError("ROOTFS_OBSERVER_CONTROL")
                for command in commands:
                    if command == ord("R"):
                        allow_restorer_exit = True
                        journal.emit(
                            {"kind": "RESTORER_EXIT_ALLOWED", "monotonic": time.monotonic()}
                        )
                    else:
                        journal.emit({"kind": "FINAL", "monotonic": time.monotonic()})
                        return
            now = time.monotonic()
            if now >= deadline:
                raise ValueError("ROOTFS_TIME_BUDGET")
            current = sampler.sample()
            if current.monotonic_seconds - last > policy.maximum_sample_gap_seconds:
                raise ValueError("ROOTFS_OBSERVER_SAMPLE_GAP")
            targets = [identity(parent["pid"])]
            invalid_states = {"Z", "T", "t", "X", "x"} if io_watch is not None else {"Z"}
            if not same_identity(targets[0], parent) or targets[0]["state"] in invalid_states:
                raise ValueError("ROOTFS_OBSERVER_PARENT_IDENTITY")
            if io_watch is not None:
                current_supervisor = identity(supervisor["pid"])
                if not same_identity(current_supervisor, supervisor) or current_supervisor[
                    "state"
                ] in {"Z", "T", "t", "X", "x"}:
                    raise ValueError("PAYLOAD_SUPERVISOR_LOST")
                targets.append(current_supervisor)
                # This sample was actually measured; the Observer cannot renew
                # the I/O lease with a Worker-supplied heartbeat.
                observation_stamps.append(current.monotonic_seconds)
                io_watch.check(
                    current.monotonic_seconds,
                    targets[0],
                    coverage=lambda start, end: require_sample_coverage(
                        observation_stamps, start, end
                    ),
                )
            try:
                target = identity(restorer_pid)
            except FileNotFoundError:
                if not allow_restorer_exit:
                    raise
            else:
                if not same_identity(target, restorer):
                    raise ValueError("ROOTFS_OBSERVER_RESTORER_IDENTITY")
                if target["state"] == "Z":
                    if not allow_restorer_exit:
                        raise ValueError("ROOTFS_OBSERVER_RESTORER_EXIT")
                else:
                    targets.append(target)
            reason = guard.evaluate(current, baseline, current.monotonic_seconds)
            if reason or current.available_bytes < 3 * 1024**3:
                raise ValueError(reason or "ROOTFS_HOST_AVAILABLE_MEMORY")
            journal.emit(
                {
                    "kind": "SAMPLE",
                    "host": current.model_dump(mode="json"),
                    "targets": targets,
                    "worker_activity": io_watch.state if io_watch else "UNKNOWN",
                    "identity": identity(os.getpid()),
                    "monotonic": current.monotonic_seconds,
                }
            )
            last = current.monotonic_seconds
            select.select([control], [], [], 0.5)
    except BaseException as error:
        try:
            journal.emit(
                {
                    "kind": "FAILURE",
                    "reason": str(error),
                    "monotonic": time.monotonic(),
                    "sender_pid": os.getpid(),
                    "target_identity": parent,
                    "planned_signal": signal.SIGTERM,
                    "signal_delivery_confirmed": False,
                }
            )
        finally:
            # Owner identity was attested before obtaining this stable pidfd.
            signal.pidfd_send_signal(parent_fd, signal.SIGTERM)
            # A stopped writer cannot handle pending SIGTERM. Wake only this
            # owned, identity-bound PID so its termination handler can unwind;
            # a healthy paused writer is never resumed by the observer.
            try:
                stopped = identity(parent["pid"])
                if same_identity(stopped, parent) and stopped["state"] in {"T", "t"}:
                    signal.pidfd_send_signal(parent_fd, signal.SIGCONT)
            except FileNotFoundError:
                pass
        raise
    finally:
        os.close(parent_fd)


class PrestartedObserver:
    def __init__(
        self,
        path: Path,
        scope: dict,
        check: Callable[[], None],
        expected_sha: str,
        restorer_pid: int,
        *,
        preflight_baseline: BuildHostSample,
        deadline: float,
    ) -> None:
        self.scope, self.preflight_check = scope, check
        if scope.get("resource_policy", {}).get("independent_io_observation"):
            # Private, exclusive append evidence survives Worker SIGKILL. The
            # Supervisor reads this same Observer-produced chain independently.
            self.journal = self._persistent(path.parent / "supervision/observer-events.jsonl")
            try:
                self.err = self._persistent(path.parent / "supervision/observer.stderr")
            except BaseException:
                self.journal.close()
                raise
        else:
            self.journal = tempfile.TemporaryFile(dir=path.parent)
            self.err = tempfile.TemporaryFile(dir=path.parent)
        self.control_read, self.control_write = os.pipe()
        self.offset, self.buffer, self.head = 0, b"", expected_sha
        self.records, self.samples = [], []
        self.ready = None
        self.process = None
        self.closing = self.closed = False
        self.final_seen = self.restorer_exit_allowed = False
        self.failure = None
        self.last = None
        try:
            self.process = subprocess.Popen(
                scope["observer_command"],
                cwd=scope["project_root"],
                env={
                    "PATH": "/usr/bin:/bin",
                    "LANG": "C.UTF-8",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONPATH": str(Path(scope["project_root"]) / "src"),
                    "AAH_ROOTFS_REVIEW_SHA256": expected_sha,
                    "AAH_ROOTFS_OBSERVER_FD": str(self.journal.fileno()),
                    "AAH_ROOTFS_OBSERVER_CONTROL_FD": str(self.control_read),
                    "AAH_ROOTFS_RESTORER_PID": str(restorer_pid),
                    "AAH_ROOTFS_PREFLIGHT_BASELINE": preflight_baseline.model_dump_json(),
                    "AAH_ROOTFS_OBSERVER_DEADLINE": str(deadline),
                },
                pass_fds=(self.journal.fileno(), self.control_read),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=self.err,
                start_new_session=True,
            )
            os.close(self.control_read)
            self.control_read = None
            bootstrap_deadline = time.monotonic() + 30
            while not self.ready or not self.samples:
                self.preflight_check()
                self.consume()
                if self.process.poll() is not None or time.monotonic() > bootstrap_deadline:
                    raise ValueError("ROOTFS_OBSERVER_BOOTSTRAP")
                time.sleep(0.02)
            if (
                self.ready["identity"]["pid"] != self.process.pid
                or self.ready["parent"]["pid"] != os.getpid()
                or self.ready["restorer"]["pid"] != restorer_pid
                or self.ready["limits"]["observed"] != scope["resources"]
                or self.ready["identity"]["uid"] != os.getuid()
                or self.ready["deadline"] != deadline
            ):
                raise ValueError("ROOTFS_OBSERVER_LIMIT_ACK")
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _persistent(path):
        from adaptive_agent_harness.harness._utils import no_symlink_ancestors

        no_symlink_ancestors(path)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        return os.fdopen(fd, "w+b", buffering=0)

    def consume(self) -> None:
        size = os.fstat(self.journal.fileno()).st_size
        if size < self.offset:
            raise ValueError("ROOTFS_OBSERVER_JOURNAL_TRUNCATED")
        if size > 32 * 1024**2 or os.fstat(self.err.fileno()).st_size > 1024**2:
            raise ValueError("ROOTFS_OBSERVER_EVIDENCE_LIMIT")
        self.buffer += os.pread(self.journal.fileno(), size - self.offset, self.offset)
        self.offset = size
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            row = Envelope.model_validate_json(line).model_dump()
            if (
                row["previous"] != self.head
                or row["sequence"] != len(self.records) + 1
                or row != packet(row["sequence"], row["previous"], row["payload"])
            ):
                raise ValueError("ROOTFS_OBSERVER_CHAIN")
            self.head = row["sha256"]
            self.records.append(row)
            if len(self.records) > 4000:
                raise ValueError("ROOTFS_OBSERVER_EVIDENCE_LIMIT")
            data = row["payload"]
            kind = data["kind"]
            if kind == "READY":
                if self.ready is not None:
                    raise ValueError("ROOTFS_OBSERVER_DUPLICATE_READY")
                self.ready, self.last = data, data["monotonic"]
            elif kind == "SAMPLE":
                host = BuildHostSample.model_validate(data["host"])
                if (
                    self.ready is None
                    or data["monotonic"] != host.monotonic_seconds
                    or host.monotonic_seconds < self.last
                    or host.monotonic_seconds > time.monotonic() + 0.05
                    or host.monotonic_seconds - self.last > 3
                    or host.observer_pid != self.ready["identity"]["pid"]
                    or host.observer_starttime != self.ready["identity"]["starttime"]
                    or not same_identity(data["identity"], self.ready["identity"])
                ):
                    raise ValueError("ROOTFS_OBSERVER_SAMPLE_IDENTITY_OR_GAP")
                expected = [self.ready["parent"]]
                if self.ready.get("supervisor") is not None:
                    expected.append(self.ready["supervisor"])
                if not self.restorer_exit_allowed or len(data["targets"]) == len(expected) + 1:
                    expected.append(self.ready["restorer"])
                invalid_states = (
                    {"Z", "T", "t", "X", "x"} if self.ready.get("supervisor") else {"Z"}
                )
                if len(data["targets"]) != len(expected) or any(
                    not same_identity(actual, wanted) or actual["state"] in invalid_states
                    for actual, wanted in zip(data["targets"], expected, strict=True)
                ):
                    raise ValueError("ROOTFS_OBSERVER_TARGET_IDENTITY")
                self.last = host.monotonic_seconds
                self.samples.append(data)
            elif kind == "FAILURE":
                raise ValueError("ROOTFS_INDEPENDENT_OBSERVER_FAILURE:" + data["reason"])
            elif kind == "RESTORER_EXIT_ALLOWED":
                self.restorer_exit_allowed = True
            elif kind == "FINAL":
                if not self.closing:
                    raise ValueError("ROOTFS_OBSERVER_EARLY_FINAL")
                self.final_seen = True
            else:
                raise ValueError("ROOTFS_OBSERVER_PROTOCOL")

    def check(self) -> None:
        if self.failure:
            raise ValueError(self.failure)
        self.consume()
        now = time.monotonic()
        if self.process.poll() is not None:
            raise ValueError("ROOTFS_OBSERVER_EXIT")
        if self.last is None or not 0 <= now - self.last <= 3:
            raise ValueError("ROOTFS_OBSERVER_HEARTBEAT_GAP")
        if not same_identity(identity(self.process.pid), self.ready["identity"]):
            raise ValueError("ROOTFS_OBSERVER_PID_REUSED")

    def require_coverage(self, start: float, end: float) -> None:
        """Real chained independent samples, never a Worker heartbeat or interpolated sample."""
        self.check()
        if not start < end <= time.monotonic() + 0.05:
            raise ValueError("PAYLOAD_IO_COVERAGE_CLOCK")
        stamps = [row["host"]["monotonic_seconds"] for row in self.samples]
        require_sample_coverage(stamps, start, end)

    def allow_restorer_exit(self) -> None:
        os.write(self.control_write, b"R")
        deadline = time.monotonic() + 3
        while not self.restorer_exit_allowed:
            self.check()
            if time.monotonic() > deadline:
                raise ValueError("ROOTFS_OBSERVER_HANDOFF_TIMEOUT")
            time.sleep(0.02)

    def snapshot(self) -> dict:
        try:
            self.consume()
        except Exception as error:
            # Preserve the failure record even if SIGTERM interrupted the writer
            # before its next poll. This remains sticky and cannot authorize work.
            self.failure = str(error)
        return {
            "contract": OBSERVER_CONTRACT,
            "ready": self.ready,
            "records": self.records,
            "tail": self.head,
            "samples": len(self.samples),
            "last": self.last,
            "closed": self.closed,
            "cleanup": getattr(self, "cleanup", None),
            "heartbeat_is_not_progress": True,
            "failure": self.failure,
            "process_returncode": self.process.poll() if self.process is not None else None,
        }

    def finish(self) -> dict:
        if self.failure:
            raise ValueError(self.failure)
        self.closing = True
        os.write(self.control_write, b"S")
        self.cleanup = observe_owned_process(
            self.process, deadline=time.monotonic() + 5, cleanup_seconds=5, observe=lambda: None
        )
        self.consume()
        if (
            not self.cleanup["cleanup_verified"]
            or self.cleanup["returncode"] != 0
            or not self.final_seen
            or self.buffer
        ):
            raise ValueError("ROOTFS_OBSERVER_CLEANUP")
        self.closed = True
        return self.snapshot()

    def close(self) -> None:
        self.closing = True
        try:
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                result = observe_owned_process(
                    self.process,
                    deadline=time.monotonic() + 5,
                    cleanup_seconds=5,
                    observe=lambda: None,
                )
                if not result["cleanup_verified"]:
                    raise ValueError("ROOTFS_OBSERVER_CLEANUP")
        finally:
            for fd in (self.control_read, self.control_write):
                if fd is not None:
                    os.close(fd)
            self.journal.close()
            self.err.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args) -> None:
        self.close()


class SupervisorObserverView(PrestartedObserver):
    """Read-only consumer of the existing Observer protocol, never a new observer."""

    def __init__(self, root: Path, seed: str, expected_ready: dict):
        import stat

        self.journal = self._reader(root / "observer-events.jsonl")
        try:
            self.err = self._reader(root / "observer.stderr")
        except BaseException:
            self.journal.close()
            raise
        for file in (self.journal, self.err):
            info = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                self.close()
                raise ValueError("ROOTFS_OBSERVER_JOURNAL_OWNER")
        self.expected_ready = expected_ready
        self.inodes = [
            (os.fstat(f.fileno()).st_dev, os.fstat(f.fileno()).st_ino)
            for f in (self.journal, self.err)
        ]
        self.paths = [root / "observer-events.jsonl", root / "observer.stderr"]
        self.offset, self.buffer, self.head = 0, b"", seed
        self.records, self.samples = [], []
        self.ready = self.process = self.last = self.failure = None
        self.closing = self.closed = self.final_seen = self.restorer_exit_allowed = False

    @staticmethod
    def _reader(path):
        from adaptive_agent_harness.harness._utils import no_symlink_ancestors

        no_symlink_ancestors(path)
        return os.fdopen(
            os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb", buffering=0
        )

    def consume(self):
        for path, file, wanted in zip(
            self.paths, (self.journal, self.err), self.inodes, strict=True
        ):
            disk, opened = path.lstat(), os.fstat(file.fileno())
            if (
                (disk.st_dev, disk.st_ino) != wanted
                or (opened.st_dev, opened.st_ino) != wanted
                or opened.st_nlink != 1
            ):
                raise ValueError("ROOTFS_OBSERVER_JOURNAL_REPLACED")
        super().consume()

    def check(self):
        if self.failure:
            raise ValueError(self.failure)
        self.consume()
        if self.ready != self.expected_ready:
            raise ValueError("ROOTFS_OBSERVER_SUPERVISOR_READY_BINDING")
        if self.last is None or not 0 <= time.monotonic() - self.last <= 3:
            raise ValueError("ROOTFS_OBSERVER_HEARTBEAT_GAP")
        observed = identity(self.ready["identity"]["pid"], include_io=False)
        if not same_identity(observed, self.ready["identity"]) or observed["state"] in {
            "Z",
            "T",
            "t",
            "X",
            "x",
        }:
            raise ValueError("ROOTFS_OBSERVER_EXIT_OR_IDENTITY")

    def close(self):
        for file in (self.journal, self.err):
            file.close()
