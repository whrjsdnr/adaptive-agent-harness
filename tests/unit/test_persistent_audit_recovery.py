"""Fresh WAL fixtures; never open historical Audit DBs for writing."""

import sqlite3
import time
from threading import Event

import pytest

from adaptive_agent_harness.contracts.buildkit_watchdog import BuildKitWatchdogPolicy
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    append_attempt_audit_batch,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.buildkit_observation import QueuedBuildAudit


def writer(sink, **kw):
    return QueuedBuildAudit(
        lambda _: None,
        BuildKitWatchdogPolicy(),
        batch_sink=sink,
        finish_storage=sink.finish_storage,
        **kw,
    )


def test_wal_full_durable_batch_trace_and_separate_checkpoint(tmp_path):
    path = tmp_path / "audit.sqlite"
    sink = PersistentAttemptAudit(path)
    q = writer(sink)
    for i in range(12):
        assert q.submit({"audit_event_id": str(i), "secret": "do-not-trace"})
    q.start()
    r = q.finish(time.monotonic() + 5)
    assert r["drained"] and r["committed"] == 12
    assert r["storage_finalization"]["verified"]
    assert (
        sink.initialization["synchronous"] == 2 and sink.initialization["wal_autocheckpoint"] == 0
    )
    assert verify_attempt_audit(path, 12)["chain_verified"]
    for t in r["timings"]:
        assert t["storage_timing"]["persistent_connection"]
        assert t["storage_timing"]["sqlite_fsync_seconds"] is None
        assert t["storage_timing"]["os_after"]["thread_cpu_seconds"] >= 0
        assert "do-not-trace" not in str(t["storage_timing"]["sqlite_trace"])
    with pytest.raises(FileExistsError, match="FRESH"):
        PersistentAttemptAudit(path)([{"audit_event_id": "new"}])


def test_real_busy_lock_is_bounded_without_replay(tmp_path):
    path = tmp_path / "audit.sqlite"
    sink = PersistentAttemptAudit(path)
    sink([{"audit_event_id": "first"}])
    blocker = sqlite3.connect(path, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    begin = time.monotonic()
    try:
        with pytest.raises(sqlite3.OperationalError) as caught:
            sink([{"audit_event_id": "blocked"}])
        assert time.monotonic() - begin < 1
        assert "begin_immediate" in caught.value.audit_timing["stages"]
    finally:
        blocker.rollback()
        blocker.close()
    sink.finish_storage()
    assert verify_attempt_audit(path, 1)["events"] == 1


def connection_delay(monkeypatch, now, stage):
    original = sqlite3.connect

    class Connection:
        def __init__(self, *a, **kw):
            self.inner = original(*a, **kw)

        def __getattr__(self, k):
            return getattr(self.inner, k)

        def execute(self, sql, *args):
            row = self.inner.execute(sql, *args)
            if sql == stage:
                now[0] += 7
            return row

    monkeypatch.setattr(sqlite3, "connect", Connection)


def test_seven_second_commit_keeps_durable_rows_but_fails_after_drain(tmp_path, monkeypatch):
    now = [0.0]
    connection_delay(monkeypatch, now, "COMMIT")
    sink = PersistentAttemptAudit(tmp_path / "a.sqlite", clock=lambda: now[0])
    q = writer(sink, clock=lambda: now[0], recover_accepted_on_failure=True)
    assert q.submit({"audit_event_id": "late"})
    q.start()
    r = q.finish(100)
    assert r["committed"] == 1 and r["acknowledged_within_budget"] == 0
    assert r["committed_over_deadline"] == 1 and r["pending"] == 0
    assert not r["drained"] and r["error"]
    assert r["storage_finalization"]["verified"]
    assert verify_attempt_audit(tmp_path / "a.sqlite", 1)["chain_verified"]


def test_checkpoint_deadline_never_reports_writer_success(tmp_path, monkeypatch):
    now = [0.0]
    connection_delay(monkeypatch, now, "PRAGMA wal_checkpoint(TRUNCATE)")
    sink = PersistentAttemptAudit(tmp_path / "a.sqlite", clock=lambda: now[0])
    q = writer(sink, clock=lambda: now[0])
    q.submit({"audit_event_id": "x"})
    q.start()
    r = q.finish(100)
    assert r["committed"] == 1 and r["acknowledged_within_budget"] == 1
    assert not r["drained"] and r["error"] == "AUDIT_STORAGE_FINALIZATION_FAILED"
    assert "CHECKPOINT_DEADLINE" in r["storage_finalization"]["error"]


def test_reader_checkpoint_contention_preserves_wal(tmp_path):
    p = tmp_path / "a.sqlite"
    sink = PersistentAttemptAudit(p)
    sink([{"audit_event_id": "a"}])
    reader = sqlite3.connect(p, isolation_level=None)
    reader.execute("BEGIN")
    assert reader.execute("SELECT count(*) FROM audit").fetchone()[0] == 1
    sink([{"audit_event_id": "b"}])
    try:
        with pytest.raises(RuntimeError, match="CHECKPOINT_INCOMPLETE"):
            sink.finish_storage()
        assert (tmp_path / "a.sqlite-wal").exists()
        assert verify_attempt_audit(p, 2)["events"] == 2
    finally:
        reader.close()


def test_writer_finalization_stall_is_bounded_and_never_success(tmp_path):
    release = Event()
    entered = Event()

    def finish():
        entered.set()
        release.wait(2)
        return {"verified": True}

    q = QueuedBuildAudit(lambda _: None, BuildKitWatchdogPolicy(), finish_storage=finish)
    q.start()
    r = q.finish(time.monotonic() + 0.05)
    assert entered.is_set() and not r["thread_stopped"] and not r["drained"]
    assert r["error"] == "AUDIT_DRAIN_TIMEOUT"
    release.set()
    q.thread.join(2)
    assert q.finish(time.monotonic() + 1)["error"] == "AUDIT_DRAIN_TIMEOUT"


def test_queue_saturation_keeps_all_accepted_records_and_failure(tmp_path):
    sink = PersistentAttemptAudit(tmp_path / "a.sqlite")
    q = writer(sink)
    for i in range(32):
        assert q.submit({"audit_event_id": str(i)})
    assert not q.submit({"audit_event_id": "overflow"})
    q.start()
    r = q.finish(time.monotonic() + 5)
    assert r["committed"] == 32 and r["rejected"] == 1 and r["pending"] == 0
    assert r["error"] == "AUDIT_QUEUE_OVERFLOW" and not r["drained"]
    assert verify_attempt_audit(tmp_path / "a.sqlite", 32)["events"] == 32


def test_connection_trace_is_opt_in_for_legacy_writer(tmp_path):
    r = append_attempt_audit_batch(tmp_path / "a.sqlite", [{"kind": "normal"}], diagnostics=True)
    assert r["stages"]["connect"]["seconds"] >= 0 and r["os_before"]
    assert any(t["operation"] == "COMMIT" for t in r["sqlite_trace"])


def test_dead_writer_is_not_an_idle_healthy_writer():
    from threading import Thread

    q = QueuedBuildAudit(lambda _: None, BuildKitWatchdogPolicy())
    q.thread = Thread(target=lambda: None)
    q.start()
    q.thread.join(1)
    assert q.health() == "AUDIT_WRITER_EXITED"
    assert not q.finish(time.monotonic() + 1)["drained"]


def test_wal_ceiling_failure_counts_commit_without_inventing_deadline(tmp_path):
    sink = PersistentAttemptAudit(tmp_path / "a.sqlite", maximum_wal_bytes=1024**2)
    q = writer(sink)
    # Both batches are accepted before start; only the second exceeds the WAL ceiling.
    for i in range(16):
        assert q.submit({"audit_event_id": str(i), "payload": "x" * 62000})
    q.start()
    report = q.finish(time.monotonic() + 5)
    assert report["committed"] == 16
    assert report["committed_over_deadline"] == 0
    assert report["committed_post_failure"] == 8
    assert report["acknowledged_within_budget"] == 8
    assert not report["drained"]
    assert verify_attempt_audit(tmp_path / "a.sqlite", 16)["events"] == 16


def test_connection_close_failure_keeps_checkpoint_and_first_error(tmp_path, monkeypatch):
    original = sqlite3.connect

    class CloseFailure:
        def __init__(self, *a, **kw):
            self.inner = original(*a, **kw)

        def __getattr__(self, k):
            return getattr(self.inner, k)

        def close(self):
            self.inner.close()
            raise OSError("injected close failure")

    monkeypatch.setattr(sqlite3, "connect", CloseFailure)
    sink = PersistentAttemptAudit(tmp_path / "a.sqlite")
    q = writer(sink)
    assert q.submit({"audit_event_id": "stored"})
    q.start()
    report = q.finish(time.monotonic() + 3)
    assert report["committed"] == 1 and not report["drained"]
    assert report["error"] == "AUDIT_STORAGE_FINALIZATION_FAILED"
    assert report["storage_finalization"]["timing"]["checkpoint"] == [0, 0, 0]
    assert report["storage_finalization"]["timing"]["verified"] is False


def test_whole_run_quantiles_do_not_depend_on_latest32_payload_ring():
    q = QueuedBuildAudit(lambda _: None, BuildKitWatchdogPolicy())
    summary = q._latency_summary([float(i) for i in range(1, 101)])
    assert (
        summary["count"] == 100
        and summary["P50"] == 50
        and summary["P95"] == 95
        and summary["max"] == 100
    )
    assert q._latency_summary([])["P95"] is None


def test_late_commit_included_in_whole_run_distribution(tmp_path, monkeypatch):
    now = [0.0]
    connection_delay(monkeypatch, now, "COMMIT")
    sink = PersistentAttemptAudit(tmp_path / "a.sqlite", clock=lambda: now[0])
    q = writer(sink, clock=lambda: now[0])
    q.submit({"audit_event_id": "late"})
    q.start()
    report = q.finish(100)
    assert report["storage_latency_seconds"]["commit"]["max"] == 7
    assert report["storage_latency_seconds"]["commit"]["count"] == 1
    assert not report["drained"]


def test_persistent_observer_factory_requires_recovery_and_storage_finalizer(tmp_path):
    from tests.unit.test_buildkit_watchdog import observation

    from adaptive_agent_harness.contracts.buildkit_watchdog import ResearchRecoveryWatchdogPolicy
    from adaptive_agent_harness.porting.runtime_build_session import persistent_audit_observation

    path = tmp_path / "a.sqlite"
    with pytest.raises(ValueError, match="WATCHDOG_REQUIRED"):
        persistent_audit_observation(observation, BuildKitWatchdogPolicy(), path)
    monitor = persistent_audit_observation(
        lambda: observation(oom_kill_count=0), ResearchRecoveryWatchdogPolicy(), path
    )
    assert not path.exists()
    assert monitor.audit.finish_storage.__self__ is monitor.audit.batch_sink
    monitor.start()
    assert monitor.ready.wait(2)
    result = monitor.finish(time.monotonic() + 3)
    assert result["verified"] and result["audit"]["storage_finalization"]["verified"]
    assert result["audit"]["storage_latency_seconds"]["commit"]["count"] >= 1
