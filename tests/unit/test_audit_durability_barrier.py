"""Personal DEV_TEST durability gates; synthetic sessions, no Docker or Agent."""

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.unit.test_research_development import review as review
from tests.unit.test_research_recovery_session import recovery as recovery

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.buildkit_watchdog import (
    BuildKitWatchdogPolicy,
    DevTestAuditDurabilityPolicy,
    ResearchRecoveryWatchdogPolicy,
)
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    _restore_durability_files,
    verify_attempt_audit,
    verify_durability_barrier,
)
from adaptive_agent_harness.runtime.buildkit_observation import QueuedBuildAudit
from adaptive_agent_harness.runtime.research_development import activate_research_session


@pytest.fixture(autouse=True)
def mock_readonly_child(monkeypatch):
    # Unit suite forbids external commands. Real child restoration is exercised
    # separately by the explicit offline diagnostic script, never called Live.
    def run(argv, **kwargs):
        assert "_restore_durability_files" in argv[2]
        assert kwargs["timeout"] == 30 and kwargs["check"] is True
        value = _restore_durability_files(*[Path(p) for p in argv[-3:]])
        return SimpleNamespace(stdout=json.dumps(value))

    monkeypatch.setattr("adaptive_agent_harness.porting.runtime_build_session.subprocess.run", run)


def queue(path, *, clock=time.monotonic):
    policy = DevTestAuditDurabilityPolicy()
    sink = PersistentAttemptAudit(path, clock=clock, durability_policy=policy)
    q = QueuedBuildAudit(
        lambda _: None,
        ResearchRecoveryWatchdogPolicy(),
        clock=clock,
        batch_sink=sink,
        finish_storage=sink.finish_storage,
        durability_policy=policy,
        recover_accepted_on_failure=True,
    )
    return q, policy


def inject_commit(monkeypatch, path, state, now):
    original = sqlite3.connect

    class Connection:
        def __init__(self, *args, **kwargs):
            self.path = str(args[0])
            self.inner = original(*args, **kwargs)

        def __getattr__(self, key):
            return getattr(self.inner, key)

        def __enter__(self):
            return self.inner.__enter__()

        def __exit__(self, *args):
            return self.inner.__exit__(*args)

        def execute(self, sql, *args):
            result = self.inner.execute(sql, *args)
            if self.path == str(path) and sql == "COMMIT" and state["armed"]:
                state["armed"] = False
                now[0] += 7
            return result

    monkeypatch.setattr(sqlite3, "connect", Connection)


def rewrite_review(recovery, policy):
    path, _, _, ledger, parent, before = recovery
    data = json.loads(path.read_text())
    data["audit_durability_policy"] = policy.model_dump(mode="json")
    path.write_text(json.dumps(data))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    approvals = tuple(
        IntegrationApproval(
            action=action,
            subject_sha256=content_hash(data),
            approved_by="OFFLINE_TEST_ONLY",
            expires_at=data["policy"]["expires_at"],
            status="APPROVED",
            review_sha256=digest,
        )
        for action in ["SESSION_OPEN", "BUILD_IMAGE", "EXECUTE_AGENT", "TERMINATE_AGENT"]
    )
    return path, digest, approvals, ledger, parent, before


def completed_fixture(recovery, monkeypatch, *, late=False):
    path, _, _, ledger, _, _ = recovery
    audit = path.parent / "audit.sqlite"
    now = [0.0]
    state = {"armed": False}
    inject_commit(monkeypatch, audit, state, now)
    q, policy = queue(audit, clock=lambda: now[0])
    q.start()
    path, sha, approvals, ledger, parent, before = rewrite_review(recovery, policy)
    a = activate_research_session(path, sha, approvals, ledger, critical_audit=q.critical)
    run, _ = a.reserve("BUILD", rationale="OFFLINE synthetic no Docker dispatch")
    state["armed"] = late
    assert q.submit({"kind": "HOST_SAMPLE", "audit_event_id": "operational-1"})
    report = q.finish(100)
    assert report["drained"]
    receipt = path.parent / "receipt.json"
    receipt.write_text(
        json.dumps({"audit": report, "scope": "OFFLINE_ONLY", "cleanup_verified": True})
    )
    digest = hashlib.sha256(receipt.read_bytes()).hexdigest()
    a.settle(run, receipt_sha256=digest, verified=True, image_id="sha256:" + "e" * 64)
    with pytest.raises(ValueError, match="BARRIER_REQUIRED"):
        a.complete(digest)
    a.complete_with_durability(audit, report, receipt)
    a.close()
    assert hashlib.sha256(parent.read_bytes()).hexdigest() == before
    return audit, report, receipt, ledger


@pytest.mark.parametrize("late", [False, True])
def test_barrier_restores_all_events_critical_intents_and_ledger(recovery, monkeypatch, late):
    audit, report, receipt, ledger = completed_fixture(recovery, monkeypatch, late=late)
    result = verify_durability_barrier(audit, report, receipt, ledger)
    assert result["verified"] and result["independent_process_restore"]
    assert result["critical_events_verified"] == 4
    assert report["committed_over_deadline"] == int(late)
    assert report["operational_delay_observed"] is late
    assert report["pending"] == 0 and report["error"] is None
    assert verify_attempt_audit(audit, 5)["events"] == 5


def test_critical_commit_late_cannot_create_authority_or_dispatch(recovery, monkeypatch):
    path, _, _, ledger, _, _ = recovery
    audit = path.parent / "audit.sqlite"
    now = [0.0]
    inject_commit(monkeypatch, audit, {"armed": True}, now)
    q, policy = queue(audit, clock=lambda: now[0])
    q.start()
    path, sha, approvals, ledger, _, _ = rewrite_review(recovery, policy)
    with pytest.raises(RuntimeError, match="AUDIT_CRITICAL"):
        activate_research_session(path, sha, approvals, ledger, critical_audit=q.critical)
    assert not ledger.exists()
    report = q.finish(100)
    assert report["committed"] == 1 and report["committed_over_deadline"] == 1
    assert not report["drained"]


def test_no_gate_is_not_authority(recovery):
    _, policy = queue(recovery[0].parent / "audit.sqlite")
    path, sha, approvals, ledger, _, _ = rewrite_review(recovery, policy)
    with pytest.raises(ValueError, match="WRITER_REQUIRED"):
        activate_research_session(path, sha, approvals, ledger)
    assert not ledger.exists()


def test_failed_critical_reservation_halts_without_run_grants(recovery):
    path, _, _, ledger, _, _ = recovery
    q, policy = queue(path.parent / "audit.sqlite")
    q.start()
    path, sha, approvals, ledger, _, _ = rewrite_review(recovery, policy)
    a = activate_research_session(path, sha, approvals, ledger, critical_audit=q.critical)
    q.finish(time.monotonic() + 2)
    with pytest.raises(RuntimeError, match="CRITICAL_REJECTED"):
        a.reserve("BUILD", rationale="Must not dispatch after Writer stopped")
    assert a.snapshot()["halted"] and not a.snapshot()["pending"]
    assert not any(e["kind"] == "RESERVE" for e in a.snapshot()["events"])
    a.close()


def test_operational_soft_delay_is_reported_hard_limit_still_fails(tmp_path):
    now = [0.0]
    q, _ = queue(tmp_path / "a.sqlite", clock=lambda: now[0])
    assert q.submit({"kind": "HOST_SAMPLE"})
    q.busy_class = "OPERATIONAL"
    q.busy_since = 0
    now[0] = 7
    assert q.health() is None and q.operational_delay_observed
    now[0] = 16
    assert q.health() == "AUDIT_WRITER_STALLED"
    assert BuildKitWatchdogPolicy().audit_writer_stall_seconds == 5


def test_caller_cannot_label_execute_as_operational(tmp_path):
    q, _ = queue(tmp_path / "a.sqlite")
    q.submit({"kind": "EXECUTE_AGENT", "audit_class": "OPERATIONAL"})
    _, event = q.queue.get_nowait()
    assert event["audit_class"] == "CRITICAL"
    q.queue.task_done()


def test_queue_overflow_preserves_accepted_rows_and_blocks_barrier(tmp_path):
    audit = tmp_path / "a.sqlite"
    q, _ = queue(audit)
    for n in range(32):
        assert q.submit({"kind": "HOST_SAMPLE", "audit_event_id": str(n)})
    assert not q.submit({"kind": "HOST_SAMPLE"})
    q.start()
    report = q.finish(time.monotonic() + 3)
    assert report["committed"] == 32 and report["pending"] == 0 and not report["drained"]
    with pytest.raises(ValueError, match="PRECONDITIONS"):
        verify_durability_barrier(audit, report, tmp_path / "receipt", tmp_path / "ledger")


@pytest.mark.parametrize(
    "fault", ["receipt", "ledger", "audit", "keys", "counts", "finalizer", "pending"]
)
def test_restore_or_barrier_failure_never_accepts(recovery, monkeypatch, fault):
    audit, report, receipt, ledger = completed_fixture(recovery, monkeypatch)
    if fault == "receipt":
        receipt.write_text("{}")
    elif fault == "ledger":
        with sqlite3.connect(ledger) as db:
            db.execute("DELETE FROM events WHERE seq=(SELECT max(seq) FROM events)")
    elif fault == "audit":
        with sqlite3.connect(audit) as db:
            db.execute("UPDATE audit SET payload='{}' WHERE seq=1")
    elif fault == "keys":
        with sqlite3.connect(audit) as db:
            db.execute("UPDATE audit_event_keys SET event_id='changed' WHERE rowid=1")
    elif fault == "counts":
        report["acknowledged_within_budget"] += 1
    elif fault == "finalizer":
        report["storage_finalization"]["verified"] = False
    else:
        report["pending"] = 1
    with pytest.raises((ValueError, KeyError, sqlite3.DatabaseError)):
        verify_durability_barrier(audit, report, receipt, ledger)


def test_drain_timeout_preserves_uncommitted_payload_and_never_recovers_success(tmp_path):
    from threading import Event

    entered, release = Event(), Event()
    audit = tmp_path / "a.sqlite"
    policy = DevTestAuditDurabilityPolicy()
    sink = PersistentAttemptAudit(audit, durability_policy=policy)

    def blocked(events):
        entered.set()
        assert release.wait(2)
        return sink(events)

    q = QueuedBuildAudit(
        lambda _: None,
        ResearchRecoveryWatchdogPolicy(),
        batch_sink=blocked,
        finish_storage=sink.finish_storage,
        durability_policy=policy,
        recover_accepted_on_failure=True,
    )
    value = {"kind": "HOST_SAMPLE", "nested": {"value": 1}, "audit_event_id": "pending"}
    assert q.submit(value)
    value["nested"]["value"] = 2
    q.start()
    assert entered.wait(1)
    report = q.finish(time.monotonic() + 0.01)
    assert not report["thread_stopped"] and not report["drained"]
    assert report["uncommitted_events"][0]["nested"]["value"] == 1
    release.set()
    q.thread.join(2)
    final = q.finish(time.monotonic() + 1)
    assert final["committed"] == 1 and not final["uncommitted_events"]
    assert final["error"] == "AUDIT_DRAIN_TIMEOUT" and not final["drained"]


def test_barrier_restore_error_appends_halt_without_rewriting_result(recovery, monkeypatch):
    path, _, _, ledger, _, _ = recovery
    q, policy = queue(path.parent / "audit.sqlite")
    q.start()
    path, sha, approvals, ledger, _, _ = rewrite_review(recovery, policy)
    a = activate_research_session(path, sha, approvals, ledger, critical_audit=q.critical)
    run, _ = a.reserve("BUILD", rationale="OFFLINE barrier failure fixture")
    report = q.finish(time.monotonic() + 3)
    receipt = path.parent / "receipt.json"
    receipt.write_text(json.dumps({"audit": report}))
    digest = hashlib.sha256(receipt.read_bytes()).hexdigest()
    a.settle(run, receipt_sha256=digest, verified=True, image_id="sha256:" + "e" * 64)

    def failed(*_):
        raise OSError("injected Receipt restoration failure")

    monkeypatch.setattr(
        "adaptive_agent_harness.porting.runtime_build_session.verify_durability_barrier", failed
    )
    with pytest.raises(OSError, match="restoration"):
        a.complete_with_durability(path.parent / "audit.sqlite", report, receipt)
    state = a.snapshot()
    assert state["halted"] and [e["kind"] for e in state["events"]][-2:] == ["COMPLETE", "HALT"]
    assert state["events"][-1]["reason"] == "FINAL_DURABILITY_BARRIER_FAILED"
    a.close()


def test_file_based_export_grace_does_not_modify_agent_or_cli(monkeypatch):
    from adaptive_agent_harness.runtime import research_entrypoint

    calls = []
    monkeypatch.setattr(research_entrypoint.time, "sleep", lambda seconds: calls.append(seconds))
    research_entrypoint.hold_completed_exports()
    assert calls == [10]
