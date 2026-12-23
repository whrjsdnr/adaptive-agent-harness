"""Observe one owned Engine request and cancel by unique build ID, never by daemon PID."""

import http.client
import json
import os
import socket
import time
from collections.abc import Callable
from pathlib import Path
from threading import Thread, Timer
from urllib.parse import parse_qs, urlencode, urlsplit

from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BuildHostSample,
    BuildKitWatchdogPolicy,
    DevTestBuildKitWatchdogPolicy,
)


def claim_build_output(output: Path, run_id: str, review_sha256: str) -> None:
    """Exclusive reservation after consent; never reset an old marker or Ledger."""
    from adaptive_agent_harness.harness._utils import no_symlink_ancestors

    no_symlink_ancestors(output)
    if not output.is_absolute() or output.parent.stat().st_uid != os.getuid():
        raise ValueError("BUILD_OUTPUT_OWNER_OR_PATH_INVALID")
    output.mkdir(mode=0o700)
    with (output / "execution-marker.json").open("x") as stream:
        json.dump(dict(run_id=run_id, review_sha256=review_sha256, max_attempts=1), stream)


def store_build_receipt(
    output: Path, result: dict, audit: Callable[[dict], None], *, timings: dict | None = None
) -> None:
    """Record storage failure separately; never replace the first build error."""
    try:
        started = time.monotonic()
        with (output / "receipt.json").open("x") as stream:
            json.dump(result, stream, allow_nan=False, indent=2)
            stream.flush()
            written = time.monotonic()
            os.fsync(stream.fileno())
            synced = time.monotonic()
        if timings is not None:
            timings.update(
                receipt_write_seconds=written - started,
                fsync_seconds=synced - written,
                receipt_started_monotonic=started,
                receipt_synced_monotonic=synced,
            )
    except BaseException as error:
        failure = dict(
            kind="RECEIPT_WRITE_FAILED",
            error=type(error).__name__,
            first_failure=result.get("first_failure"),
        )
        secondary = []
        try:
            audit(failure)
        except BaseException as secondary_error:
            secondary.append(
                dict(stage="AUDIT_FAILURE_REPORT", type=type(secondary_error).__name__)
            )
        failure["secondary_errors"] = secondary
        try:
            with (output / "receipt-write-failure.json").open("x") as stream:
                json.dump(failure, stream, allow_nan=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException as secondary_error:
            error.add_note("Secondary Receipt evidence failure: " + type(secondary_error).__name__)
        raise


class LinuxBuildHostSampler:
    def __init__(
        self, disk_roots: tuple[Path, ...], *, proc: Path = Path("/proc"), observe_oom: bool = False
    ):
        if not disk_roots or any(not p.is_absolute() or not p.is_dir() for p in disk_roots):
            raise ValueError("BUILDKIT_DISK_ROOT_UNVERIFIED")
        self.disk_roots, self.proc = disk_roots, proc
        self.observe_oom = observe_oom
        self.last_timings = {}
        self.active_stage = None
        self.active_started = None
        self.previous_cpu = None
        self.pid = os.getpid()
        self.starttime = self._identity()

    def _identity(self):
        raw = self._read("proc_identity", self.proc / str(self.pid) / "stat")
        return int(raw[raw.rfind(")") + 2 :].split()[19])

    def _read(self, label, path):
        self.active_stage = label
        start = time.monotonic()
        self.active_started = start
        try:
            return path.read_text()
        finally:
            self.last_timings[label] = time.monotonic() - start
            self.active_stage = None
            self.active_started = None

    def sample(self) -> BuildHostSample:
        self.last_timings = {}
        if self._identity() != self.starttime:
            raise ValueError("BUILD_OBSERVER_PID_CHANGED")
        memory = {}
        for line in self._read("proc_meminfo", self.proc / "meminfo").splitlines():
            key, _, value = line.partition(":")
            if key in {"MemAvailable", "SwapTotal", "SwapFree"}:
                parts = value.split()
                if len(parts) != 2 or parts[1] != "kB":
                    raise ValueError("BUILD_MEMINFO_INVALID")
                memory[key] = int(parts[0]) * 1024
        swap = memory["SwapTotal"] - memory["SwapFree"]
        if swap < 0:
            raise ValueError("BUILD_SWAP_INVALID")

        def pressure(name):
            rows = {}
            for line in self._read("psi_" + name, self.proc / "pressure" / name).splitlines():
                fields = line.split()
                rows[fields[0]] = float(dict(p.split("=", 1) for p in fields[1:])["avg10"])
            return rows["some"], rows["full"]

        memory_some, memory_full = pressure("memory")
        cpu_some, cpu_full = pressure("cpu")
        cpu = list(
            map(int, self._read("proc_cpu_stat", self.proc / "stat").splitlines()[0].split()[1:9])
        )
        if len(cpu) != 8:
            raise ValueError("BUILD_CPU_STAT_INVALID")
        busy = None
        if self.previous_cpu is not None:
            delta = [a - b for a, b in zip(cpu, self.previous_cpu, strict=True)]
            if min(delta) < 0:
                raise ValueError("BUILD_CPU_COUNTER_RESET")
            if sum(delta) > 0:
                busy = 100 * (1 - (delta[3] + delta[4]) / sum(delta))
        self.previous_cpu = cpu
        io = {}
        for line in self._read("proc_diskstats", self.proc / "diskstats").splitlines():
            fields = line.split()
            if len(fields) < 14:
                raise ValueError("BUILD_DISKSTAT_INVALID")
            io[fields[2]] = (int(fields[5]), int(fields[9]))
        if not io:
            raise ValueError("BUILD_DISKSTAT_MISSING")
        disks = {}
        for root in self.disk_roots:
            self.active_stage = "statvfs:" + str(root)
            start = time.monotonic()
            self.active_started = start
            try:
                vfs = os.statvfs(root)
            finally:
                self.last_timings["statvfs:" + str(root)] = time.monotonic() - start
                self.active_stage = None
                self.active_started = None
            disks[str(root)] = vfs.f_bavail * vfs.f_frsize
        oom_kills = None
        if self.observe_oom:
            vmstat = dict(
                line.split()
                for line in self._read("proc_vmstat", self.proc / "vmstat").splitlines()
            )
            oom_kills = int(vmstat["oom_kill"])
        return BuildHostSample(
            monotonic_seconds=time.monotonic(),
            available_bytes=memory["MemAvailable"],
            swap_used_bytes=swap,
            memory_some_avg10=memory_some,
            memory_full_avg10=memory_full,
            cpu_some_avg10=cpu_some,
            cpu_full_avg10=cpu_full,
            cpu_busy_percent=busy,
            disk_free_bytes=disks,
            disk_io_sectors=io,
            observer_pid=self.pid,
            observer_starttime=self.starttime,
            timings_seconds=dict(self.last_timings),
            oom_kill_count=oom_kills,
        )


def pressure_violation(
    sample: BuildHostSample, baseline: BuildHostSample, policy: BuildKitWatchdogPolicy
) -> str | None:
    dev = isinstance(policy, DevTestBuildKitWatchdogPolicy)
    if dev:
        if (sample.observer_pid, sample.observer_starttime) != (
            baseline.observer_pid,
            baseline.observer_starttime,
        ) or set(sample.disk_free_bytes) != set(baseline.disk_free_bytes):
            return "HOST_OBSERVATION_IDENTITY_CHANGED"
        if sample.oom_kill_count is None or baseline.oom_kill_count is None:
            return "HOST_OOM_EVIDENCE_MISSING"
        if sample.oom_kill_count < baseline.oom_kill_count:
            return "HOST_OOM_COUNTER_RESET"
        if sample.oom_kill_count > baseline.oom_kill_count:
            return "HOST_OOM_DETECTED"
        if sample.available_bytes < policy.critical_available_bytes:
            return "HOST_MEMORY_CRITICAL"
    if not dev and sample.available_bytes < policy.minimum_available_bytes:
        return "HOST_MEMORY_LOW"
    if (
        sample.memory_some_avg10 > policy.maximum_memory_some_avg10
        or sample.memory_full_avg10 > policy.maximum_memory_full_avg10
    ):
        return "HOST_MEMORY_PRESSURE"
    if sample.cpu_some_avg10 > policy.maximum_cpu_some_avg10:
        return "HOST_CPU_PRESSURE"
    if (
        not sample.disk_free_bytes
        or min(sample.disk_free_bytes.values()) < policy.minimum_disk_free_bytes
    ):
        return "HOST_DISK_LOW"
    if sample.swap_used_bytes - baseline.swap_used_bytes > policy.maximum_swap_growth_bytes:
        return "HOST_SWAP_GROWTH"
    if set(sample.disk_free_bytes) != set(baseline.disk_free_bytes) or (
        sample.observer_pid,
        sample.observer_starttime,
    ) != (baseline.observer_pid, baseline.observer_starttime):
        return "HOST_OBSERVATION_IDENTITY_CHANGED"
    return None


class OwnedEngineBuild:
    """No subprocess to signal: one HTTP thread owns only its Unix-socket request."""

    def __init__(
        self, route: str, body: bytes, build_id: str, *, endpoint: str = "/var/run/docker.sock"
    ):
        from uuid import UUID

        if str(UUID(build_id)) != build_id:
            raise ValueError("BUILD_ID_INVALID")
        query = parse_qs(urlsplit(route).query)
        if (
            urlsplit(route).path != "/v1.52/build"
            or "buildid" in query
            or query.get("version") != ["2"]
            or query.get("networkmode") != ["none"]
        ):
            raise ValueError("OWNED_COPY_BUILD_ROUTE_REQUIRED")
        self.route = route + "&" + urlencode({"buildid": build_id})
        self.body, self.build_id, self.endpoint = body, build_id, endpoint
        self.raw = bytearray()
        self.response_complete = False
        self.http_status = None
        self.transport_error = None
        self.engine_error = None
        self.image_id = None
        self.stream = None
        self.timings = {}
        self.thread = Thread(target=self._run, name="owned-build-" + build_id, daemon=True)

    def _measure(self, label, operation):
        start = time.monotonic()
        try:
            return operation()
        finally:
            end = time.monotonic()
            old = self.timings.get(label, {})
            self.timings[label] = dict(
                count=old.get("count", 0) + 1,
                total_seconds=old.get("total_seconds", 0) + end - start,
                maximum_seconds=max(old.get("maximum_seconds", 0), end - start),
                last_start=start,
                last_end=end,
            )

    def _run(self):
        connection = None
        try:
            self.stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.stream.settimeout(300)
            self._measure("build_connect", lambda: self.stream.connect(self.endpoint))
            connection = http.client.HTTPConnection("localhost", timeout=300)
            connection.sock = self.stream
            self._measure(
                "build_request_send",
                lambda: connection.request(
                    "POST",
                    self.route,
                    body=self.body,
                    headers={"Content-Type": "application/x-tar"},
                ),
            )
            response = self._measure("build_response_wait", connection.getresponse)
            self.http_status = response.status
            while True:
                chunk = self._measure("build_stream_read", lambda: response.read1(65536))
                if not chunk:
                    break
                self.raw.extend(chunk)
                if len(self.raw) > 8 * 1024**2:
                    raise ValueError("BUILD_RESPONSE_LIMIT")
            for line in bytes(self.raw).splitlines():
                item = self._measure("build_stream_JSON", lambda line=line: json.loads(line))
                if item.get("errorDetail") or item.get("error"):
                    self.engine_error = str(item.get("errorDetail", item.get("error")))[:4096]
                if isinstance(item.get("aux"), dict) and item["aux"].get("ID"):
                    self.image_id = item["aux"]["ID"]
            self.response_complete = True
        except BaseException as error:
            self.transport_error = type(error).__name__ + ":" + str(error)[:512]
        finally:
            if connection is not None:
                connection.close()
            if self.stream is not None:
                self.stream.close()

    def start(self):
        self.thread.start()

    def alive(self):
        return self.thread.is_alive()

    def cancel(self, timeout: float) -> bool:
        stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stream.settimeout(timeout)
        connection = http.client.HTTPConnection("localhost", timeout=timeout)

        def abort_cancel_transport():
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = Timer(timeout, abort_cancel_transport)
        timer.daemon = True
        timer.start()
        try:
            stream.connect(self.endpoint)
            connection.sock = stream
            connection.request(
                "POST", "/v1.52/build/cancel?" + urlencode({"id": self.build_id}), body=b""
            )
            response = connection.getresponse()
            response.read(65537)
            return response.status == 200
        finally:
            timer.cancel()
            connection.close()
            stream.close()

    def close_transport(self):
        if self.stream is not None:
            try:
                self.stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def terminal(self):
        return bool(
            not self.alive()
            and self.response_complete
            and self.http_status == 200
            and (self.engine_error or self.image_id)
        )

    def success(self):
        return bool(
            self.terminal() and self.image_id and not self.engine_error and not self.transport_error
        )


def observe_owned_build(
    job,
    sample: Callable[[], BuildHostSample],
    policy: BuildKitWatchdogPolicy,
    emit: Callable[[dict], None],
    *,
    clock=time.monotonic,
    sleep=time.sleep,
    monitor=None,
) -> dict:
    """Controller polls memory-only state; observation and Audit have separate threads."""
    from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation

    owned_monitor = monitor is None
    monitor = monitor or BuildObservation(sample, policy, emit, clock=clock)
    if owned_monitor:
        monitor.start()
    result = None
    start = clock()
    dispatched = False
    failure = None
    try:
        while not monitor.ready.is_set():
            failure = monitor.poll()
            if failure:
                break
            sleep(min(0.02, policy.interval_seconds))
        failure = failure or monitor.poll()
        if failure:
            result = dict(
                status="BLOCKED",
                first_failure=failure,
                dispatched=False,
                cleanup_verified=True,
                daemon_job_terminal=None,
            )
        else:
            job.start()
            dispatched = True
            while True:
                failure = monitor.poll()
                if clock() - start >= policy.build_seconds:
                    failure = failure or "BUILD_TIMEOUT"
                if failure:
                    break
                if not job.alive():
                    result = dict(
                        status="COMPLETED" if job.success() else "FAILED",
                        first_failure=None if job.success() else "ENGINE_BUILD_FAILED",
                        dispatched=True,
                        cleanup_verified=job.terminal(),
                        daemon_job_terminal=job.terminal(),
                    )
                    break
                sleep(policy.interval_seconds)
            if failure:
                monitor.fail(failure, "BUILD_CONTROLLER")
                deadline = clock() + policy.cancel_seconds
                cancel_ack = False
                cancel_error = None
                cancel_start = clock()
                try:
                    cancel_ack = job.cancel(max(0.001, deadline - clock()))
                except BaseException as error:
                    cancel_error = type(error).__name__
                cancel_end = clock()
                while job.alive() and clock() < deadline:
                    sleep(min(policy.interval_seconds, max(0, deadline - clock())))
                daemon_terminal = job.terminal()
                if job.alive():
                    job.close_transport()
                    end = deadline + policy.cleanup_seconds
                    while job.alive() and clock() < end:
                        sleep(min(policy.interval_seconds, max(0, end - clock())))
                result = dict(
                    status="BLOCKED",
                    first_failure=failure,
                    dispatched=True,
                    cancel_acknowledged=cancel_ack,
                    cancel_error=cancel_error,
                    cancel_started_monotonic=cancel_start,
                    cancel_finished_monotonic=cancel_end,
                    cancel_seconds=cancel_end - cancel_start,
                    local_transport_terminated=not job.alive(),
                    daemon_job_terminal=daemon_terminal,
                    cleanup_verified=bool(cancel_ack and daemon_terminal and not job.alive()),
                    cleanup_deadline=deadline + policy.cleanup_seconds,
                )
    finally:
        if owned_monitor:
            state = monitor.finish(
                (result or {}).get("cleanup_deadline", clock() + policy.cleanup_seconds)
            )
            if result is None:
                result = dict(
                    status="BLOCKED",
                    first_failure=state["first_failure"] or "CONTROLLER_FAILED",
                    dispatched=dispatched,
                    cleanup_verified=False,
                )
            result["observation"] = state
            if not state["verified"]:
                result["status"] = "BLOCKED"
                result["first_failure"] = result.get("first_failure") or state["first_failure"]
                # A safety failure may be expected; cleanup depends on writer/observer shutdown.
                result["cleanup_verified"] = bool(
                    result["cleanup_verified"]
                    and state["observer_stopped"]
                    and state["audit"]["drained"]
                )
    return result
