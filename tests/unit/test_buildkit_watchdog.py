"""No Docker: pressure faults plus a real Unix-socket HTTP cancellation fixture."""

import json
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BuildHostSample,
    BuildKitWatchdogPolicy,
)
from adaptive_agent_harness.runtime.buildkit_watchdog import (
    LinuxBuildHostSampler,
    OwnedEngineBuild,
    observe_owned_build,
    pressure_violation,
)


def observation(**kw):
    values = dict(
        monotonic_seconds=0,
        available_bytes=5 * 1024**3,
        swap_used_bytes=0,
        memory_some_avg10=0,
        memory_full_avg10=0,
        cpu_some_avg10=0,
        cpu_full_avg10=0,
        cpu_busy_percent=100,
        disk_free_bytes={"/disk": 10 * 1024**3},
        disk_io_sectors={"disk": (100, 100)},
        observer_pid=10,
        observer_starttime=10,
    )
    return BuildHostSample(**(values | kw))


@pytest.mark.parametrize(
    "change,expected",
    [
        ({"available_bytes": 4 * 1024**3 - 1}, "HOST_MEMORY_LOW"),
        ({"memory_some_avg10": 11}, "HOST_MEMORY_PRESSURE"),
        ({"memory_full_avg10": 6}, "HOST_MEMORY_PRESSURE"),
        ({"cpu_some_avg10": 81}, "HOST_CPU_PRESSURE"),
        ({"disk_free_bytes": {"/disk": 1}}, "HOST_DISK_LOW"),
        ({"swap_used_bytes": 256 * 1024**2 + 1}, "HOST_SWAP_GROWTH"),
        ({"observer_starttime": 11}, "HOST_OBSERVATION_IDENTITY_CHANGED"),
    ],
)
def test_pressure_fail_closed(change, expected):
    assert (
        pressure_violation(observation(**change), observation(), BuildKitWatchdogPolicy())
        == expected
    )


def test_cpu_busy_alone_is_not_oom_or_pressure():
    assert pressure_violation(observation(), observation(), BuildKitWatchdogPolicy()) is None
    with pytest.raises(ValueError):
        BuildKitWatchdogPolicy(minimum_available_bytes=3 * 1024**3)


class FakeJob:
    def __init__(self, *, completed=False, cancel_ack=True, daemon_terminal=True):
        self.started = False
        self.running = not completed
        self.ack, self.proof = cancel_ack, daemon_terminal
        self.cancels = 0
        self.closed = False

    def start(self):
        self.started = True

    def alive(self):
        return self.running

    def success(self):
        return not self.running and not self.cancels

    def terminal(self):
        return not self.running and self.proof

    def cancel(self, timeout):
        self.cancels += 1
        if self.proof:
            self.running = False
        return self.ack

    def close_transport(self):
        self.running = False
        self.closed = True


class Clock:
    value = 0

    def now(self):
        return self.value

    def sleep(self, delay):
        self.value += delay


def test_preflight_failure_never_dispatches():
    job = FakeJob()
    result = observe_owned_build(
        job, lambda: observation(available_bytes=1), BuildKitWatchdogPolicy(), lambda _: None
    )
    assert result["status"] == "BLOCKED" and not job.started and job.cancels == 0


@pytest.mark.parametrize(
    "fault", ["ram", "observation", "timeout", "cancel_failure", "gap", "sample_log_failure"]
)
def test_inflight_stop_preserves_first_error_and_requires_terminal_proof(fault):
    clock = Clock()
    job = FakeJob(cancel_ack=fault != "cancel_failure", daemon_terminal=fault != "cancel_failure")
    calls = []

    def sample():
        calls.append(1)
        if len(calls) > 1:
            if fault == "observation":
                raise PermissionError("proc denied")
            if fault == "gap":
                clock.value += 2
            if fault == "timeout":
                clock.value += 301
        return observation(
            monotonic_seconds=clock.value,
            available_bytes=1
            if len(calls) > 1 and fault in {"ram", "cancel_failure"}
            else 5 * 1024**3,
        )

    def emit(_):
        if len(calls) > 1 and fault == "sample_log_failure":
            raise OSError("disk full")

    # Controller unit port: concurrent producer/writer behavior is tested separately.
    class ScriptedMonitor:
        ready = threading.Event()
        ready.set()

        def poll(self):
            if not job.started or fault == "timeout":
                return None
            return {
                "ram": "HOST_MEMORY_LOW",
                "cancel_failure": "HOST_MEMORY_LOW",
                "gap": "HOST_OBSERVATION_GAP",
                "observation": "OBSERVATION_FAILED:PermissionError",
                "sample_log_failure": "AUDIT_WRITER_FAILED:OSError",
            }[fault]

        def fail(self, *args):
            pass

    result = observe_owned_build(
        job,
        sample,
        BuildKitWatchdogPolicy(),
        emit,
        clock=clock.now,
        sleep=clock.sleep,
        monitor=ScriptedMonitor(),
    )
    assert result["status"] == "BLOCKED" and result["first_failure"] and job.cancels == 1
    assert result["cleanup_verified"] == (fault != "cancel_failure")
    if fault == "cancel_failure":
        assert result["first_failure"] == "HOST_MEMORY_LOW" and job.closed
        assert not result["daemon_job_terminal"]


def test_success_and_engine_failure_are_distinct():
    result = observe_owned_build(
        FakeJob(completed=True), observation, BuildKitWatchdogPolicy(), lambda _: None
    )
    assert result["status"] == "COMPLETED" and result["cleanup_verified"]
    job = FakeJob(completed=True)
    job.cancels = 1
    result = observe_owned_build(job, observation, BuildKitWatchdogPolicy(), lambda _: None)
    assert result["status"] == "FAILED" and result["first_failure"] == "ENGINE_BUILD_FAILED"


def run_local_unix_http_fixture(tmp_path, cancel):
    requested = []
    stopped = threading.Event()
    entered = threading.Event()
    build_id = str(uuid4())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            requested.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.path.startswith("/v1.52/build/cancel?"):
                stopped.set()
                body = b""
            else:
                entered.set()
                if cancel:
                    assert stopped.wait(3)
                item = (
                    {"errorDetail": {"message": "context canceled"}}
                    if cancel
                    else {"aux": {"ID": "sha256:" + "a" * 64}}
                )
                body = json.dumps(item).encode() + b"\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

    path = tmp_path / "engine.sock"
    with Server(str(path), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        job = OwnedEngineBuild(
            "/v1.52/build?version=2&networkmode=none", b"data", build_id, endpoint=str(path)
        )
        job.start()
        assert entered.wait(2), job.transport_error
        if cancel:
            assert job.cancel(2)
        job.thread.join(timeout=2)
        assert not job.alive() and job.terminal() and job.success() == (not cancel)
        assert "buildid=" + build_id in requested[0]
        if cancel:
            assert requested[1] == "/v1.52/build/cancel?id=" + build_id
        server.shutdown()
        thread.join(timeout=2)


def test_real_host_sample_is_not_daemon_accounting(tmp_path):
    sampler = LinuxBuildHostSampler((tmp_path.absolute(),))
    first = sampler.sample()
    time.sleep(0.02)
    second = sampler.sample()
    assert first.observer_pid == second.observer_pid and second.available_bytes > 0
    assert second.source_scope == "HOST_GLOBAL_NOT_BUILD_ATTRIBUTED" and second.disk_io_sectors
    assert second.cpu_busy_percent is not None


def test_proc_failure_is_not_a_success_sample(tmp_path):
    with pytest.raises(FileNotFoundError):
        LinuxBuildHostSampler((tmp_path.absolute(),), proc=tmp_path / "missing")


def test_invalid_or_foreign_build_id_not_cancelled():
    with pytest.raises(ValueError):
        OwnedEngineBuild("/v1.52/build?version=2&networkmode=none", b"", "foreign")
    with pytest.raises(ValueError):
        OwnedEngineBuild("/v1.52/build?version=2&networkmode=host", b"", str(uuid4()))


def test_no_daemon_terminal_evidence_from_transport_loss():
    job = OwnedEngineBuild("/v1.52/build?version=2&networkmode=none", b"", str(uuid4()))
    job.http_status = 200
    job.transport_error = "ConnectionResetError"
    assert not job.terminal() and not job.success()


def test_duplicate_claim_never_resets_marker(tmp_path):
    from adaptive_agent_harness.runtime.buildkit_watchdog import claim_build_output

    root = tmp_path / "owned"
    claim_build_output(root, str(uuid4()), "a" * 64)
    original = (root / "execution-marker.json").read_bytes()
    with pytest.raises(FileExistsError):
        claim_build_output(root, str(uuid4()), "b" * 64)
    assert (root / "execution-marker.json").read_bytes() == original


def test_receipt_failure_preserves_first_error_and_audit(tmp_path, monkeypatch):
    from adaptive_agent_harness.runtime.buildkit_watchdog import store_build_receipt

    original = Path.open

    def denied(path, *args, **kwargs):
        if path.name == "receipt.json":
            raise OSError("fixture storage failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied)
    events = []
    result = dict(first_failure="HOST_MEMORY_LOW")
    with pytest.raises(OSError):
        store_build_receipt(tmp_path, result, events.append)
    assert result["first_failure"] == events[0]["first_failure"] == "HOST_MEMORY_LOW"
    assert (
        json.loads((tmp_path / "receipt-write-failure.json").read_text())["kind"]
        == "RECEIPT_WRITE_FAILED"
    )
