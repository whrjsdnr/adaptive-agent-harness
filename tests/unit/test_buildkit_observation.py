"""Independent safety observation under bounded audit and deliberately stalled readers."""

import threading
import time

from tests.unit.test_buildkit_watchdog import FakeJob, observation

from adaptive_agent_harness.contracts.buildkit_watchdog import BuildKitWatchdogPolicy
from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation, QueuedBuildAudit
from adaptive_agent_harness.runtime.buildkit_watchdog import observe_owned_build


def sample():
    return observation(monotonic_seconds=time.monotonic())


def test_slow_audit_writer_does_not_block_sampling():
    release = threading.Event()
    entered = threading.Event()

    def sink(event):
        entered.set()
        assert release.wait(3)

    monitor = BuildObservation(sample, BuildKitWatchdogPolicy(), sink)
    monitor.start()
    try:
        assert entered.wait(1)
        time.sleep(1.25)
        assert monitor.poll() is None
        assert monitor.sample_count >= 4
        assert monitor.max_gap < 1
    finally:
        release.set()
        report = monitor.finish(time.monotonic() + 3)
    assert report["verified"] and report["audit"]["enqueued"] == report["audit"]["committed"]
    assert max(row["duration_seconds"] for row in report["audit"]["timings"]) >= 1.2


def test_queue_overflow_is_latched_not_dropped_as_success():
    entered = threading.Event()
    release = threading.Event()

    def sink(event):
        entered.set()
        assert release.wait(2)

    writer = QueuedBuildAudit(sink, BuildKitWatchdogPolicy())
    writer.start()
    assert writer.submit({"kind": "FIRST"}) and entered.wait(1)
    for n in range(32):
        assert writer.submit({"kind": "QUEUED", "n": n})
    assert not writer.submit({"kind": "OVERFLOW"})
    assert writer.health() == "AUDIT_QUEUE_OVERFLOW"
    release.set()
    result = writer.finish(time.monotonic() + 2)
    assert not result["drained"] and result["rejected"] == 1


def test_writer_failure_blocks_even_when_build_exit_was_successful():
    def sink(event):
        raise OSError("fixture")

    result = observe_owned_build(FakeJob(completed=True), sample, BuildKitWatchdogPolicy(), sink)
    assert result["status"] == "BLOCKED"
    assert result["observation"]["audit"]["error"].startswith("AUDIT_WRITER_FAILED")
    assert not result["observation"]["audit"]["drained"]


def test_controller_detects_stalled_sample_before_its_read_returns():
    reading = threading.Event()
    release = threading.Event()
    calls = []

    class Job(FakeJob):
        def cancel(self, timeout):
            assert reading.is_set() and not release.is_set()
            release.set()
            return super().cancel(timeout)

    def delayed_sample():
        calls.append(1)
        if len(calls) > 1:
            reading.set()
            assert release.wait(3)
        return sample()

    job = Job()
    result = observe_owned_build(job, delayed_sample, BuildKitWatchdogPolicy(), lambda _: None)
    assert result["first_failure"] == "HOST_OBSERVATION_GAP" and job.cancels == 1
    assert result["observation"]["failure_stage"] == "CONTROLLER_STALE_HEARTBEAT"
    assert result["cleanup_verified"] and result["observation"]["audit"]["drained"]


def test_observer_scheduling_delay_is_identified():
    class DelayEvent:
        def __init__(self):
            self.event = threading.Event()
            self.calls = 0

        def is_set(self):
            return self.event.is_set()

        def set(self):
            self.event.set()

        def wait(self, seconds):
            self.calls += 1
            if self.calls == 2:
                time.sleep(1.25)
            return self.event.wait(max(0, seconds))

    monitor = BuildObservation(sample, BuildKitWatchdogPolicy(), lambda _: None)
    monitor.stop = DelayEvent()
    monitor.start()
    while not monitor.ready.wait(0.05):
        pass
    result = observe_owned_build(
        FakeJob(), sample, BuildKitWatchdogPolicy(), lambda _: None, monitor=monitor
    )
    closed = monitor.finish(time.monotonic() + 3)
    assert result["first_failure"] == "HOST_OBSERVATION_GAP"
    assert not closed["verified"] and closed["observer_stopped"]
    assert max(row["excess_seconds"] for row in closed["observer_wait_timings"]) > 1


def test_audit_size_limit_blocks_oversized_record():
    writer = QueuedBuildAudit(lambda _: None, BuildKitWatchdogPolicy())
    writer.start()
    assert writer.submit({"kind": "OVERSIZED", "data": "x" * 65536})
    result = writer.finish(time.monotonic() + 1)
    assert result["error"] == "AUDIT_WRITER_FAILED:ValueError" and not result["drained"]


def test_proc_read_timing_is_in_sample(tmp_path):
    from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler

    s = LinuxBuildHostSampler((tmp_path,)).sample()
    assert set(s.timings_seconds) >= {
        "proc_meminfo",
        "psi_memory",
        "psi_cpu",
        "proc_cpu_stat",
        "proc_diskstats",
    }
    assert all(value >= 0 for value in s.timings_seconds.values())


def test_writer_stall_and_failed_drain_never_become_success():
    entered = threading.Event()
    release = threading.Event()
    now = [0.0]

    def sink(event):
        entered.set()
        assert release.wait(2)

    writer = QueuedBuildAudit(sink, BuildKitWatchdogPolicy(), clock=lambda: now[0])
    writer.start()
    assert writer.submit({"kind": "BLOCKED_WRITE"})
    assert entered.wait(1)
    now[0] = 6
    assert writer.health() == "AUDIT_WRITER_STALLED"
    report = writer.finish(6.01)
    assert not report["drained"] and not report["thread_stopped"]
    release.set()
    writer.thread.join(timeout=1)
    assert not writer.thread.is_alive() and writer.health() == "AUDIT_WRITER_STALLED"


def test_delayed_proc_read_is_timed_separately_and_cannot_delay_cancel(tmp_path, monkeypatch):
    import os
    from pathlib import Path

    from adaptive_agent_harness.runtime.buildkit_watchdog import LinuxBuildHostSampler

    proc = tmp_path / "proc"
    (proc / str(os.getpid())).mkdir(parents=True)
    (proc / "pressure").mkdir()
    (proc / str(os.getpid()) / "stat").write_text(
        f"{os.getpid()} (fixture) S " + " ".join(["0"] * 18 + ["1"])
    )
    (proc / "meminfo").write_text("MemAvailable: 5242880 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n")
    for name in ["memory", "cpu"]:
        (proc / "pressure" / name).write_text("some avg10=0\nfull avg10=0\n")
    (proc / "stat").write_text("cpu 10 0 10 100 0 0 0 0\n")
    (proc / "diskstats").write_text("8 0 disk " + " ".join(["0"] * 11) + "\n")
    release = threading.Event()
    entered = threading.Event()
    calls = []
    original = Path.read_text

    def read(path, *args, **kwargs):
        if path == proc / "meminfo":
            calls.append(1)
            if len(calls) > 1:
                entered.set()
                assert release.wait(3)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    sampler = LinuxBuildHostSampler((tmp_path,), proc=proc)

    class Job(FakeJob):
        def cancel(self, timeout):
            assert entered.is_set() and not release.is_set()
            release.set()
            return super().cancel(timeout)

    records = []
    result = observe_owned_build(Job(), sampler.sample, BuildKitWatchdogPolicy(), records.append)
    assert result["first_failure"] == "HOST_OBSERVATION_GAP"
    assert result["observation"]["failure_details"]["pending_io_stage"] == "proc_meminfo"
    assert max(row["sample"]["timings_seconds"]["proc_meminfo"] for row in records) > 0.7
    assert result["cleanup_verified"]
