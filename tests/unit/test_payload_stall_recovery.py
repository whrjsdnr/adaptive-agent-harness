"""Offline kernel-state/chain fixtures, not actual disk-stall or Vision success."""

import hashlib
import json
import os
import sqlite3
from pathlib import Path

import pytest
from tests.unit.test_payload_io_observation import setup_control

from adaptive_agent_harness.data.local import DataFailure
from adaptive_agent_harness.porting.rootfs_io import PayloadIOWatch
from adaptive_agent_harness.porting.wheel_checkpoint import (
    halted_source_evidence,
    verify_halted_source_evidence,
)
from adaptive_agent_harness.runtime import rootfs_observer as observer
from adaptive_agent_harness.runtime.wheel_payload import (
    collect_payload_failure,
    payload_failure_primary,
)


@pytest.mark.parametrize("agent", ["drone", "mog2", "light-python"])
def test_os_d_wait_requires_real_coverage_and_cannot_renew_deadline(tmp_path, agent):
    clock, _, io, path, _, cover = setup_control(tmp_path)
    watch = PayloadIOWatch(path, "a" * 64, clock=clock)
    with io.span("File Write", agent):
        pass
    watch.check(clock(), {"state": "R"})
    stamps = [0.0]

    def coverage(start, end):
        stamps.extend(i * 0.5 for i in range(1, int(end * 2) + 1) if i * 0.5 > stamps[-1])
        observer.require_sample_coverage(stamps, start, end)

    clock.sleep(3.739)
    watch.check(clock(), {"state": "D"}, coverage=coverage)
    assert watch.state == "IO_WAIT" and watch.sequence == 2 and not cover
    clock.sleep(1)
    watch.check(clock(), {"state": "S"}, coverage=coverage)
    assert watch.state == "OBSERVATION_DELAY"
    clock.sleep(26)
    with pytest.raises(TimeoutError, match="KERNEL_WAIT_DEADLINE"):
        watch.check(clock(), {"state": "D"}, coverage=coverage)
    os.close(io.fd)


@pytest.mark.parametrize("state", ["R", "S", "T", "Z"])
def test_journal_silence_without_os_wait_still_fails(tmp_path, state):
    clock, _, io, path, *_ = setup_control(tmp_path)
    watch = PayloadIOWatch(path, "a" * 64, clock=clock)
    watch.check(clock(), {"state": "R"})
    clock.sleep(3.739)
    with pytest.raises(ValueError, match="WORKER"):
        watch.check(clock(), {"state": state}, coverage=lambda *_: None)
    os.close(io.fd)


def test_observer_gap_during_worker_d_is_never_normalized(tmp_path):
    clock, _, io, path, *_ = setup_control(tmp_path)
    watch = PayloadIOWatch(path, "a" * 64, clock=clock)
    watch.check(clock(), {"state": "R"})
    clock.sleep(3.739)
    with pytest.raises(ValueError, match="COVERAGE_MISSING"):
        watch.check(
            clock(),
            {"state": "D"},
            coverage=lambda start, end: observer.require_sample_coverage([0], start, end),
        )
    assert watch.state == "HALTED"
    os.close(io.fd)


def view_fixture(tmp_path, monkeypatch):
    now = [1.0]
    monkeypatch.setattr(observer.time, "monotonic", lambda: now[0])
    me = {"pid": 123, "starttime": 456, "uid": os.getuid(), "state": "D"}
    ready = {"kind": "READY", "identity": me, "parent": me, "restorer": me, "monotonic": 1.0}
    monkeypatch.setattr(observer, "identity", lambda *a, **kw: me)
    path = tmp_path / "observer-events.jsonl"
    path.touch(mode=0o600)
    (tmp_path / "observer.stderr").touch(mode=0o600)
    fd = os.open(path, os.O_WRONLY)
    journal = observer.Journal(fd, "a" * 64)
    journal.emit(ready)
    return observer.SupervisorObserverView(tmp_path, "a" * 64, ready), now, path, fd, journal


@pytest.mark.parametrize(
    "fault", ["delay", "truncate", "replace", "hardlink", "fake_ready", "dead"]
)
def test_supervisor_consumer_enforces_observer_evidence(tmp_path, monkeypatch, fault):
    view, now, path, fd, _ = view_fixture(tmp_path, monkeypatch)
    try:
        view.check()  # D with a fresh real envelope is not proof of disk failure.
        if fault == "delay":
            now[0] = 4.001
        elif fault == "truncate":
            path.write_bytes(b"")
        elif fault == "replace":
            replacement = tmp_path / "replacement"
            replacement.write_bytes(path.read_bytes())
            replacement.replace(path)
        elif fault == "hardlink":
            os.link(path, tmp_path / "alias")
        elif fault == "fake_ready":
            view.expected_ready = {**view.expected_ready, "deadline": 999}
        else:
            monkeypatch.setattr(
                observer, "identity", lambda *a, **kw: {**view.ready["identity"], "state": "Z"}
            )
        with pytest.raises((ValueError, OSError)):
            view.check()
    finally:
        os.close(fd)
        view.close()


def test_proc_evidence_records_missing_fields_without_disk_attribution(tmp_path, monkeypatch):
    me = observer.identity(os.getpid(), include_io=False)
    root = tmp_path / str(me["pid"])
    root.mkdir()
    (root / "status").write_text("State:\tD\nName:\tprivate-name\nThreads:\t1\n")
    result = observer.process_diagnostics(me, proc=tmp_path)
    assert result["status"]["State"] == "D"
    assert "Name" not in result["status"]
    assert result["wchan"] is None and result["errors"]["wchan"] == "FileNotFoundError"
    assert result["wait_cause"].startswith("UNKNOWN")
    monkeypatch.setattr(
        observer, "identity", lambda *a, **kw: {**me, "starttime": me["starttime"] + 1}
    )
    with pytest.raises(ValueError, match="PID_IDENTITY"):
        observer.process_diagnostics(me, proc=tmp_path)


def collector_fixture(tmp_path):
    execution = tmp_path / "execution"
    execution.mkdir(mode=0o700)
    path = execution / "audit.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE audit (seq INTEGER, payload TEXT, previous TEXT, digest TEXT)")
        raw = json.dumps({"kind": "PAYLOAD_START"})
        previous = "0" * 64
        db.execute(
            "INSERT INTO audit VALUES (1,?,?,?)",
            (raw, previous, hashlib.sha256((previous + raw).encode()).hexdigest()),
        )
    scope = {"session_id": "synthetic", "plan_sha256": "a" * 64, "environment_sha256": "b" * 64}
    evidence = {
        "review_sha256": "c" * 64,
        "child_returncode": -9,
        "kernel_termination_signal": 9,
        "process_cleanup": {
            "first_failure": {"reason": "SYNTHETIC_IO_STALL"},
            "cleanup_verified": True,
        },
        "helper_cleanup": [],
        "checkpoint": {"journal_complete_rows": 3, "durable_completed_files": 2},
    }
    return execution, scope, evidence


def test_post_kill_receipt_restores_audit_without_rewriting_original(tmp_path):
    execution, scope, evidence = collector_fixture(tmp_path)
    original = (execution / "audit.sqlite3").read_bytes()
    result = collect_payload_failure(execution, scope, evidence, tmp_path / "collection")
    receipt = json.loads(Path(result["path"]).read_text())
    assert receipt["first_failure"]["reason"] == "SYNTHETIC_IO_STALL"
    assert receipt["signal"] == 9 and receipt["exit_code"] == -9
    assert receipt["audit"]["chain"]["events"] == 1 and receipt["audit"]["chain"]["chain_verified"]
    assert not receipt["audit"]["queue_drain_confirmed"]
    assert receipt["published_files"] == 3 and not receipt["full_payload_integrity_verified"]
    assert not receipt["reservation_settled_by_this_collector"]
    assert (execution / "audit.sqlite3").read_bytes() == original
    assert not (execution / "receipt.json").exists()


def test_nonzero_exit_does_not_erase_reported_primary_failure(tmp_path):
    execution, scope, evidence = collector_fixture(tmp_path)
    evidence["process_cleanup"]["first_failure"] = {"reason": "OWNED_PROCESS_EXIT_FAILED"}
    evidence["first_failure"] = {"reason": "SYNTHETIC_AUDIT_COMMIT_FAILURE"}
    evidence["worker_reported_failure"] = {"reason": "SYNTHETIC_AUDIT_COMMIT_FAILURE"}
    result = collect_payload_failure(execution, scope, evidence, tmp_path / "primary-error")
    body = json.loads(Path(result["path"]).read_text())
    assert body["first_failure"]["reason"] == "SYNTHETIC_AUDIT_COMMIT_FAILURE"
    assert body["supervisor_observed_failure"]["reason"] == "OWNED_PROCESS_EXIT_FAILED"
    assert body["worker_reported_failure"]["reason"] == "SYNTHETIC_AUDIT_COMMIT_FAILURE"


@pytest.mark.parametrize(
    "fault",
    [None, "supervisor_first", "missing_time", "bad_pid", "nonfinite", "not_halted", "same_time"],
)
def test_receipt_orders_only_attested_worker_ack_before_observer_exit(tmp_path, fault):
    _, _, evidence = collector_fixture(tmp_path)
    observed = {"reason": "ROOTFS_OBSERVER_EXIT_OR_IDENTITY"}
    evidence.update(
        child_pid=42, first_failure=observed, supervisor_observed_failure_monotonic=101.0
    )
    evidence["process_cleanup"]["first_failure"] = observed
    evidence["worker_reported_failure"] = {
        "status": "HALTED",
        "reason": "PAYLOAD_RESOURCE_READINESS_WAIT_EXHAUSTED",
        "type": "TimeoutError",
        "stop_ack": {
            "kind": "PYTHON_UNWIND_ENTERED_NOT_PROCESS_EXIT",
            "pid": 42,
            "monotonic": 100.0,
        },
    }
    if fault == "supervisor_first":
        evidence["supervisor_observed_failure_monotonic"] = 99.0
    elif fault == "missing_time":
        evidence["supervisor_observed_failure_monotonic"] = None
    elif fault == "bad_pid":
        evidence["worker_reported_failure"]["stop_ack"]["pid"] = 43
    elif fault == "nonfinite":
        evidence["worker_reported_failure"]["stop_ack"]["monotonic"] = float("nan")
    elif fault == "not_halted":
        evidence["worker_reported_failure"]["status"] = "COMPLETE"
    elif fault == "same_time":
        evidence["supervisor_observed_failure_monotonic"] = 100.0
    primary, bound = payload_failure_primary(evidence)
    if fault is None:
        assert primary["reason"] == "PAYLOAD_RESOURCE_READINESS_WAIT_EXHAUSTED"
        assert bound["order"] == "WORKER_ERROR_REPORTED_BEFORE_SUPERVISOR_OBSERVATION"
    else:
        assert primary == observed
        assert bound["order"] != "WORKER_ERROR_REPORTED_BEFORE_SUPERVISOR_OBSERVATION"


def test_audit_failure_is_secondary_and_receipt_failure_is_preserved(tmp_path, monkeypatch):
    execution, scope, evidence = collector_fixture(tmp_path)
    (execution / "audit.sqlite3").write_bytes(b"broken sqlite")
    result = collect_payload_failure(execution, scope, evidence, tmp_path / "audit-broken")
    body = json.loads(Path(result["path"]).read_text())
    assert body["first_failure"]["reason"] == "SYNTHETIC_IO_STALL"
    assert body["secondary_errors"][0]["stage"] == "AUDIT_SQLITE_RECOVERY"
    real_open = Path.open

    def fail_receipt(path, *args, **kwargs):
        if path.name == "receipt.json":
            raise OSError("SYNTHETIC_RECEIPT_IO_FAILURE")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_receipt)
    with pytest.raises(OSError, match="RECEIPT_IO_FAILURE"):
        collect_payload_failure(execution, scope, evidence, tmp_path / "receipt-broken")
    error = json.loads((tmp_path / "receipt-broken/receipt-write-failure.json").read_text())
    assert error["first_failure"]["reason"] == "SYNTHETIC_IO_STALL"
    assert (tmp_path / "receipt-broken/collector-error.json").exists()


@pytest.mark.parametrize("fault", [None, "scope", "file", "cleanup", "success"])
def test_detached_failure_receipt_is_explicitly_bound_to_halted_source(tmp_path, fault):
    execution, scope, evidence = collector_fixture(tmp_path)
    dead = {"pid": 1073741824, "starttime": 0, "uid": os.getuid()}
    pf = {"observer": {"identity": dead, "parent": dead, "restorer": dead}}
    policy = {
        "session_id": scope["session_id"],
        "review_sha256": evidence["review_sha256"],
        "materialization_plan_sha256": scope["plan_sha256"],
        "environment_sha256": scope["environment_sha256"],
    }
    for name, body in (
        ("session-policy.json", policy),
        ("plan.json", {}),
        ("process-preflight.json", pf),
    ):
        (execution / name).write_text(json.dumps(body))
    with sqlite3.connect(execution / "authority.sqlite") as db:
        db.execute("CREATE TABLE events (seq INTEGER, payload TEXT, previous TEXT, digest TEXT)")
        raw, prior = json.dumps({"kind": "HALT"}), "0" * 64
        db.execute(
            "INSERT INTO events VALUES (1,?,?,?)",
            (raw, prior, hashlib.sha256(("1" + prior + raw).encode()).hexdigest()),
        )
    payload = execution / "payload"
    payload.mkdir(mode=0o700)
    with pytest.raises(DataFailure, match="UNSAFE_OR_MISSING_DATA"):
        halted_source_evidence(payload)  # No fabricated failure.json in the old session.
    receipt = Path(
        collect_payload_failure(execution, scope, evidence, tmp_path / "closure")["path"]
    )
    if fault == "file":
        (execution / "plan.json").write_text('{"changed":true}')
    elif fault is not None:
        data = json.loads(receipt.read_text())
        if fault == "scope":
            data["session_id"] = "OTHER_SESSION"
        elif fault == "cleanup":
            data["cleanup"]["cleanup_verified"] = False
        else:
            data["full_payload_integrity_verified"] = True
        receipt.write_text(json.dumps(data))
    if fault is not None:
        with pytest.raises(ValueError, match="FAILURE_RECEIPT"):
            halted_source_evidence(payload, failure_receipt=receipt)
    else:
        proof = halted_source_evidence(payload, failure_receipt=receipt)
        verify_halted_source_evidence(proof)
        assert str(receipt) in proof["files"] and proof["source_ledger_halted"]
        assert not (execution / "failure.json").exists()
