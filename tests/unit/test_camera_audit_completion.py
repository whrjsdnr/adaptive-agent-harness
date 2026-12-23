"""Strict simulation Audit barriers; fresh SQLite fixtures, no Docker execution."""

import hashlib
import json
import time
from threading import Event

import pytest

from adaptive_agent_harness.contracts.px4_simulation import SimulationResourcePolicy
from adaptive_agent_harness.porting.camera_runtime import (
    restore_camera_completion,
    validate_helper_export,
)
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.buildkit_observation import QueuedBuildAudit


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def queue(tmp_path, *, wrap=None, clock=time.monotonic):
    sink = PersistentAttemptAudit(tmp_path / "audit.sqlite3", clock=clock)
    writer = QueuedBuildAudit(
        lambda _: None,
        SimulationResourcePolicy(),
        batch_sink=wrap(sink) if wrap else sink,
        finish_storage=sink.finish_storage,
        clock=clock,
    )
    writer.start()
    return writer


def event(action):
    return {
        "kind": action,
        "audit_event_id": action,
        "audit_class": "CRITICAL",
        "run_id": "fixture-run",
        "scope_sha256": "a" * 64,
        "review_sha256": "b" * 64,
    }


def fixture(tmp_path):
    writer = queue(tmp_path)
    acks = []
    try:
        for kind in ("SESSION_OPEN", "INVOKE_TOOL", "TERMINATE_AGENT"):
            acks.append(writer.commit_barrier(event(kind), deadline=time.monotonic() + 5))
    finally:
        result = writer.finish(time.monotonic() + 5)
    assert writer.durable_at == {}  # Regression: no Research policy/map.
    helper = b"\x7fELF\x02\x01" + b"\0" * 12 + b"\x3e\x00" + b"\0" * 44
    target = tmp_path / "gz-camera"
    target.write_bytes(helper)
    target.chmod(0o755)
    artifact = validate_helper_export(tmp_path, hashlib.sha256(helper).hexdigest(), 1024)
    common = dict(
        status="PENDING_DURABILITY",
        run_id="fixture-run",
        session_id="fixture-session",
        scope_sha256="a" * 64,
        review_sha256="b" * 64,
        counts={"probe_used": 0, "helper_compiles_used": 0},
        audit_sha256=digest(tmp_path / "audit.sqlite3"),
        critical_receipts=acks,
    )
    ledger = dict(common)
    (tmp_path / "ledger.json").write_text(json.dumps(ledger))
    receipt = dict(
        common,
        audit=result,
        helper_export=artifact,
        ledger_sha256=digest(tmp_path / "ledger.json"),
        first_failure=None,
        secondary_errors=[],
        cleanup={
            "removed": True,
            "owned_remaining": 0,
            "remaining_descendants": [],
            "foreign_container_ids_preserved": True,
        },
    )
    (tmp_path / "receipt.json").write_text(json.dumps(receipt))
    return receipt, ledger


def test_critical_commit_restore_and_ungenerated_durable_map(tmp_path):
    fixture(tmp_path)
    result = restore_camera_completion(tmp_path)
    assert (
        result["verified"]
        and result["audit"]["events"] == 3
        and result["critical_events_verified"] == 3
    )


def test_queue_acceptance_does_not_acknowledge_uncommitted_event(tmp_path):
    entered, release, returned = Event(), Event(), Event()

    def wrap(sink):
        def write(events):
            entered.set()
            assert release.wait(2)
            return sink(events)

        return write

    writer = queue(tmp_path, wrap=wrap)
    from threading import Thread

    outcome = []

    def barrier():
        outcome.append(writer.commit_barrier(event("SESSION_OPEN"), deadline=time.monotonic() + 5))
        returned.set()

    thread = Thread(target=barrier)
    thread.start()
    try:
        assert entered.wait(1) and not returned.is_set()
        assert writer.written == 0 and writer.enqueued == 1
        release.set()
        thread.join(2)
        assert returned.is_set() and outcome[0]["durable"]
    finally:
        release.set()
        thread.join(2)
        result = writer.finish(time.monotonic() + 5)
    assert result["drained"]


def test_writer_failure_never_acknowledges(tmp_path):
    def wrap(sink):
        def fail(events):
            raise OSError("fixture write failure")

        return fail

    writer = queue(tmp_path, wrap=wrap)
    try:
        with pytest.raises(RuntimeError, match="BARRIER_FAILED"):
            writer.commit_barrier(event("SESSION_OPEN"), deadline=time.monotonic() + 5)
    finally:
        result = writer.finish(time.monotonic() + 5)
    assert not result["drained"] and result["committed"] == 0


def test_late_commit_remains_failure_even_if_saved(tmp_path):
    now = [0.0]

    def wrap(sink):
        def late(events):
            proof = sink(events)
            now[0] += 7
            return proof

        return late

    writer = queue(tmp_path, wrap=wrap, clock=lambda: now[0])
    try:
        with pytest.raises(TimeoutError, match="BARRIER_DEADLINE"):
            writer.commit_barrier(event("SESSION_OPEN"), deadline=5)
    finally:
        result = writer.finish(10)
    assert (
        not result["drained"] and verify_attempt_audit(tmp_path / "audit.sqlite3", 1)["events"] == 1
    )


def test_counters_without_transaction_proof_do_not_pass(tmp_path):
    writer = queue(tmp_path, wrap=lambda _: lambda events: {})
    try:
        with pytest.raises(RuntimeError, match="PROOF_MISSING"):
            writer.commit_barrier(event("SESSION_OPEN"), deadline=time.monotonic() + 5)
    finally:
        assert not writer.finish(time.monotonic() + 5)["drained"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("pending", 1),
        ("committed", 2),
        ("thread_stopped", False),
        ("storage_finalization", {"verified": False}),
    ],
)
def test_final_gate_blocks_queue_count_and_checkpoint(tmp_path, field, value):
    receipt, _ = fixture(tmp_path)
    receipt["audit"][field] = value
    (tmp_path / "receipt.json").write_text(json.dumps(receipt))
    with pytest.raises(ValueError, match="WRITER_INCOMPLETE"):
        restore_camera_completion(tmp_path)


@pytest.mark.parametrize("target", ["receipt", "ledger"])
def test_receipt_ledger_mismatch(tmp_path, target):
    receipt, ledger = fixture(tmp_path)
    data = receipt if target == "receipt" else ledger
    data["run_id"] = "wrong-run"
    (tmp_path / (target + ".json")).write_text(json.dumps(data))
    with pytest.raises(ValueError, match="LEDGER_BINDING"):
        restore_camera_completion(tmp_path)


def test_duplicate_completion_rejected(tmp_path):
    writer = queue(tmp_path)
    try:
        writer.commit_barrier(event("SESSION_OPEN"), deadline=time.monotonic() + 5)
        with pytest.raises(RuntimeError, match="REJECTED"):
            writer.commit_barrier(event("SESSION_OPEN"), deadline=time.monotonic() + 5)
    finally:
        result = writer.finish(time.monotonic() + 5)
    assert not result["drained"] and result["committed"] == 1


def test_halted_session_cannot_be_reclassified_or_changed(tmp_path):
    receipt, ledger = fixture(tmp_path)
    receipt["status"] = ledger["status"] = "HALTED"
    for name, data in [("receipt", receipt), ("ledger", ledger)]:
        (tmp_path / (name + ".json")).write_text(json.dumps(data))
    before = {p.name: digest(p) for p in tmp_path.iterdir() if p.is_file()}
    with pytest.raises(ValueError, match="STATUS_INVALID"):
        restore_camera_completion(tmp_path)
    assert before == {p.name: digest(p) for p in tmp_path.iterdir() if p.is_file()}


def test_artifact_lost_after_cleanup_blocks_final_receipt(tmp_path):
    fixture(tmp_path)
    (tmp_path / "gz-camera").write_bytes(b"changed after export")
    with pytest.raises(ValueError, match="ARTIFACT_CHANGED"):
        restore_camera_completion(tmp_path)
