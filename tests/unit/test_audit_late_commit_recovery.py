"""Deterministic late-COMMIT reproduction in new temporary DBs, never old evidence."""

import json
import sqlite3
from threading import Event

import pytest
from tests.unit.test_buildkit_watchdog import observation

from adaptive_agent_harness.contracts.buildkit_watchdog import BuildKitWatchdogPolicy
from adaptive_agent_harness.porting.runtime_build_session import (
    append_attempt_audit_batch,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.buildkit_observation import BuildObservation, QueuedBuildAudit


def delayed_connection(monkeypatch, now, *, entered=None, release=None):
    original = sqlite3.connect
    delayed = [False]

    class Connection:
        def __init__(self, *args, **kwargs):
            self.connection = original(*args, **kwargs)

        def __getattr__(self, key):
            return getattr(self.connection, key)

        def execute(self, sql, *args):
            result = self.connection.execute(sql, *args)
            if sql == "COMMIT" and not delayed[0]:
                delayed[0] = True
                if entered:
                    entered.set()
                    assert release.wait(3)
                now[0] += 7.4
            return result

    monkeypatch.setattr(sqlite3, "connect", Connection)


def test_committed_over_deadline_preserves_physical_fact(monkeypatch, tmp_path):
    now = [0.0]
    delayed_connection(monkeypatch, now)
    path = tmp_path / "audit.sqlite"
    with pytest.raises(TimeoutError, match="COMMITTED_OVER_DEADLINE") as error:
        append_attempt_audit_batch(
            path, [{"audit_event_id": "a"}, {"audit_event_id": "b"}], clock=lambda: now[0]
        )
    timing = error.value.audit_timing
    assert timing["transaction_complete"] is True
    assert timing["committed"] == 2
    assert timing["deadline_exceeded"] is True
    assert timing["committed_event_ids"] == ["a", "b"]
    assert timing["stages"]["commit"]["seconds"] == 7.4
    assert verify_attempt_audit(path, 2)["chain_verified"]


@pytest.mark.parametrize("recover", [False, True])
def test_failed_writer_accounts_durable_rows_and_optional_pending_drain(
    monkeypatch, tmp_path, recover
):
    now = [0.0]
    entered, release = Event(), Event()
    delayed_connection(monkeypatch, now, entered=entered, release=release)
    path = tmp_path / "audit.sqlite"
    writer = QueuedBuildAudit(
        lambda _: None,
        BuildKitWatchdogPolicy(),
        clock=lambda: now[0],
        batch_sink=lambda events: append_attempt_audit_batch(path, events, clock=lambda: now[0]),
        recover_accepted_on_failure=recover,
    )
    assert writer.submit({"audit_event_id": "a"})
    assert writer.submit({"audit_event_id": "b"})
    writer.start()
    assert entered.wait(1)
    assert writer.submit({"audit_event_id": "pending"})
    release.set()
    result = writer.finish(100)
    assert result["thread_stopped"]
    assert result["error"].startswith("AUDIT_WRITER_FAILED")
    assert not result["drained"]  # Failure can never turn into execution success.
    assert result["committed_over_deadline"] == 2
    expected = 3 if recover else 2
    assert result["committed"] == expected
    assert verify_attempt_audit(path, expected)["events"] == expected
    assert result["pending"] == (0 if recover else 1)
    assert result["delivery_complete"] is recover
    assert result["acknowledged_within_budget"] == (1 if recover else 0)
    assert not writer.submit({"audit_event_id": "new-after-failure"})


def test_uncertain_write_is_not_replayed_or_counted(tmp_path):
    calls = []

    def uncertain(events):
        calls.append(events)
        raise OSError("commit outcome unknown")

    writer = QueuedBuildAudit(
        lambda _: None,
        BuildKitWatchdogPolicy(),
        batch_sink=uncertain,
        recover_accepted_on_failure=True,
    )
    assert writer.submit({"audit_event_id": "uncertain"})
    writer.start()
    result = writer.finish(__import__("time").monotonic() + 2)
    assert len(calls) == 1
    assert result["committed"] == 0 and not result["delivery_complete"]
    assert [e["audit_event_id"] for e in result["failed_records"]] == ["uncertain"]
    assert not result["drained"]


def test_triggering_sample_survives_audit_failure():
    pressure = observation(memory_full_avg10=6.0)

    def failed(_):
        raise OSError("disk")

    monitor = BuildObservation(lambda: pressure, BuildKitWatchdogPolicy(), failed)
    monitor.start()
    assert monitor.ready.wait(1)
    report = monitor.finish(__import__("time").monotonic() + 2)
    assert report["first_failure"] == "HOST_MEMORY_PRESSURE"
    assert report["failure_details"]["sample"]["memory_full_avg10"] == 6.0
    assert report["last_sample"]["memory_full_avg10"] == 6.0
    assert not report["verified"]
    json.dumps(report, allow_nan=False)


def test_opt_in_batch_window_coalesces_records_without_weakening_failure_policy():
    import time

    batches = []
    writer = QueuedBuildAudit(
        lambda _: None,
        BuildKitWatchdogPolicy(),
        batch_sink=lambda records: batches.append(records),
        batch_window_seconds=0.2,
    )
    writer.start()
    assert writer.submit({"audit_event_id": "first"})
    time.sleep(0.02)
    assert writer.submit({"audit_event_id": "second"})
    result = writer.finish(time.monotonic() + 2)
    assert result["drained"] and result["committed"] == 2
    assert len(batches) == 1 and len(batches[0]) == 2
    with pytest.raises(ValueError, match="BATCH_WINDOW_INVALID"):
        QueuedBuildAudit(lambda _: None, BuildKitWatchdogPolicy(), batch_window_seconds=2)
