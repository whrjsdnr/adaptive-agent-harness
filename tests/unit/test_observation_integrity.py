"""Independent clocks and synthetic inert files; no real Agent execution."""

import base64
import hashlib
import json
import os
import stat
import tracemalloc
import zipfile

import pytest
from pydantic import ValidationError
from tests.unit.test_harness_campaign import setup_campaign as setup_campaign
from tests.unit.test_io_adaptation import context as context

from adaptive_agent_harness.contracts.io_adaptation import IOStrategy, ProcessObservation
from adaptive_agent_harness.porting.runtime_build_session import PersistentAttemptAudit
from adaptive_agent_harness.porting.vision_packaging import (
    materialize_wheel_runtime_payload,
    plan_wheel_runtime_payload,
    verify_wheel_runtime_payload,
)
from adaptive_agent_harness.porting.wheel_checkpoint import (
    WheelPayloadRecovery,
    inspect_resume_source,
    verify_payload_checkpoints,
)
from adaptive_agent_harness.runtime.resource_reassessment import (
    observation_integrity,
    replay_materialization_wait,
)
from adaptive_agent_harness.runtime.wheel_payload import finalize_payload_audit


def with_sources(data, missing=None, stopped=None):
    records = []
    for source in ("WORKER", "OBSERVER", "SUPERVISOR"):
        for i, row in enumerate(data.samples):
            if source == missing and 4 <= i <= 12:
                continue
            records.append(
                ProcessObservation(
                    source=source,
                    timestamp=row.at,
                    sequence=i + 1,
                    validity="VALID",
                    psi_window="AVG10",
                    process_state="STOPPED" if source == stopped and i == 5 else "S",
                    measurements={"rss": 100},
                    evidence_sha256="a" * 64,
                )
            )
    return data.model_copy(update={"observations": tuple(records), "materialization_trace": True})


@pytest.mark.parametrize("missing", ["WORKER", "OBSERVER", "SUPERVISOR"])
def test_source_gap_stays_unknown_and_does_not_contaminate_other_roles(context, missing):
    _, data, _ = context
    data = with_sources(data, missing=missing)
    result = replay_materialization_wait(data, IOStrategy())
    assert result["classification"] == "INSUFFICIENT_OBSERVATION"
    assert result["state"] == "UNKNOWN" and result["throughput_improvement"] is None
    for role, status in observation_integrity(data).items():
        assert status["status"] == ("INSUFFICIENT_OBSERVATION" if role == missing else "EVALUABLE")
        assert not status["progress_verified"]


def test_observed_supervisor_stop_is_unsafe(context):
    _, data, _ = context
    result = replay_materialization_wait(with_sources(data, stopped="SUPERVISOR"), IOStrategy())
    assert (
        result["classification"] == "POLICY_UNSAFE" and result["reason"] == "OBSERVED_PROCESS_STOP"
    )


@pytest.mark.parametrize(
    "field,value", [("memory_full", 21), ("oom", 1), ("audit_ok", False), ("checkpoint_ok", False)]
)
def test_known_protection_after_gap_is_not_hidden(context, field, value):
    _, data, _ = context
    data = with_sources(data, missing="WORKER")
    rows = list(data.samples)
    rows[-1] = rows[-1].model_copy(update={field: value})
    result = replay_materialization_wait(
        data.model_copy(update={"samples": tuple(rows)}), IOStrategy()
    )
    assert result["classification"] == "POLICY_UNSAFE" and result["state"] == "HALTED"


def test_terminal_total_preserves_budget_failure_without_inventing_recovery(context):
    _, data, _ = context
    rows = tuple(r.model_copy(update={"at": r.at + 500, "phase": "PAUSED"}) for r in data.samples)
    # Clock origin is the first recorded sample, so terminal evidence must fit it.
    data = data.model_copy(
        update={
            "samples": rows,
            "materialization_trace": True,
            "terminal_pause_seconds": 12.758991,
            "terminal_total_pause_seconds": 480.285272,
            "terminal_observed_at": 1000.0,
            "terminal_evidence_sha256": "b" * 64,
        }
    )
    data = type(data).model_validate(data.model_dump())
    failed = replay_materialization_wait(
        data, IOStrategy(pause_budget_seconds=480, single_pause_seconds=90)
    )
    assert failed["reason"] == "PAYLOAD_RESOURCE_PAUSE_BUDGET"
    assert failed["terminal_total_pause_seconds"] == 480.285272
    assert not failed["full_payload_verified"]
    with pytest.raises(ValidationError, match="TERMINAL_TOTAL"):
        type(data).model_validate({**data.model_dump(), "terminal_evidence_sha256": None})


def test_missing_sample_cannot_carry_fabricated_resource_values():
    with pytest.raises(ValidationError, match="FABRICATE"):
        ProcessObservation(
            source="WORKER",
            timestamp=1,
            sequence=1,
            validity="MISSING",
            missing_sample_reason="NOT_RECORDED",
            psi_window="UNKNOWN",
            measurements={"rss": 0},
            evidence_sha256="a" * 64,
        )


@pytest.mark.parametrize("failed", [False, True])
def test_audit_terminal_proof_is_persisted_once_and_never_upgraded(tmp_path, failed):
    audit = PersistentAttemptAudit(tmp_path / "audit.sqlite3")
    audit([{"kind": "START"}])
    if failed:
        audit.clock = lambda: 100.0
        # Inject a real SQLite checkpoint failure, not a successful result mock.
        audit.db.execute("BEGIN IMMEDIATE")
    binding = {"session_id": "fixture", "review_sha256": "a" * 64}
    proof = finalize_payload_audit(audit, tmp_path, binding)
    assert proof["queue_pending_count"] == 0
    assert proof["committed_events"] == 1
    assert proof["status"] == ("DRAIN_UNKNOWN" if failed else "DRAIN_VERIFIED")
    if failed:
        assert proof["error"] is not None
    before = (tmp_path / "audit-finalization.json").read_bytes()
    assert finalize_payload_audit(audit, tmp_path, binding) == proof
    assert (tmp_path / "audit-finalization.json").read_bytes() == before
    with pytest.raises(RuntimeError, match="FINALIZED"):
        audit([{"kind": "LATE"}])


def test_audit_commit_failure_is_not_a_zero_pending_success(tmp_path):
    audit = PersistentAttemptAudit(tmp_path / "audit.sqlite3")
    audit([{"audit_event_id": "one"}])
    with pytest.raises(ValueError, match="DUPLICATE"):
        audit([{"audit_event_id": "one"}])
    proof = finalize_payload_audit(audit, tmp_path, {"session_id": "fixture"})
    assert proof["status"] == "DRAIN_UNKNOWN" and proof["queue_pending_count"] is None
    assert proof["submitted_events"] == 2 and proof["committed_events"] == 1


def large_bundle(tmp_path):
    size = 16 * 1024**2
    chunk = b"\x7fELF" + bytes(262144 - 4)
    wheel = tmp_path / "fixture-1-py3-none-any.whl"
    members = []
    record = []

    def entry(name, blocks):
        info = zipfile.ZipInfo(name)
        info.external_attr = (stat.S_IFREG | 0o644) << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        digest = hashlib.sha256()
        total = 0
        with archive.open(info, "w") as f:
            for block in blocks:
                f.write(block)
                digest.update(block)
                total += len(block)
        members.append(
            dict(
                package="fixture",
                path=name,
                sha256=digest.hexdigest(),
                bytes=total,
                mode=stat.S_IFREG | 0o644,
            )
        )
        record.append(
            f"{name},sha256={base64.urlsafe_b64encode(digest.digest()).rstrip(b'=').decode()},{total}\n"
        )

    with zipfile.ZipFile(wheel, "w") as archive:
        entry("fixture/small.py", [b"VALUE=1\n"])
        entry("fixture/large.so", (chunk for _ in range(size // len(chunk))))
        entry(
            "fixture-1.dist-info/METADATA", [b"Metadata-Version: 2.1\nName: fixture\nVersion: 1\n"]
        )
        entry(
            "fixture-1.dist-info/RECORD",
            [("".join(record) + "fixture-1.dist-info/RECORD,,\n").encode()],
        )
    with wheel.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    sources = [
        dict(
            path=str(wheel),
            artifact=dict(
                name="fixture",
                version="1",
                filename=wheel.name,
                sha256=digest,
                size_bytes=wheel.stat().st_size,
                origin="LOCK",
            ),
        )
    ]
    plan = plan_wheel_runtime_payload(sources, members, [], environment_sha256="a" * 64)
    os.chmod(tmp_path, 0o700)
    return plan


def test_streaming_large_elf_interrupt_preserves_partial_and_resumes_atomically(
    tmp_path, monkeypatch
):
    plan = large_bundle(tmp_path)
    out = tmp_path / "payload"
    recovery = WheelPayloadRecovery(out, plan, checkpoint_every=1)
    original = zipfile.ZipExtFile.read
    read_sizes = []

    def bounded(self, n=-1):
        if self.name.endswith("large.so"):
            assert 0 < n <= 1024**2
            read_sizes.append(n)
        return original(self, n)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", bounded)
    seen = 0

    def stop(kind, count):
        nonlocal seen
        if kind == "MEMBER_READ_WRITE_HASH":
            seen += count
            if seen > 6 * 1024**2:
                raise InterruptedError("SYNTHETIC_STOP")

    with pytest.raises(InterruptedError):
        materialize_wheel_runtime_payload(
            out, plan, authorize=lambda _: True, observe=stop, recovery=recovery
        )
    assert not (out / "fixture/large.so").exists()
    pending = list(recovery.directory.glob("pending-*"))
    assert pending
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in pending)
    cp = verify_payload_checkpoints(recovery.directory, plan)
    assert cp["durable_completed_files"] == 1
    resume = inspect_resume_source(out, plan, observe=lambda *_: None)
    folder = tmp_path / "next"
    folder.mkdir(mode=0o700)
    recovery2 = WheelPayloadRecovery(folder / "payload", plan, resume=resume, checkpoint_every=1)
    tracemalloc.start()
    result = materialize_wheel_runtime_payload(
        folder / "payload",
        plan,
        authorize=lambda _: True,
        observe=lambda *_: None,
        recovery=recovery2,
    )
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 14 * 1024**2
    assert verify_wheel_runtime_payload(folder / "payload", plan, result, observe=lambda *_: None)[
        "integrity_verified"
    ]
    assert result["recovery"]["reused_verified_copies"] == 1
    assert not list(recovery2.directory.glob("pending-*"))
    assert all(p.exists() for p in pending)
    assert not (out / "fixture/large.so").exists() and read_sizes


def test_finalization_evidence_write_failure_is_separate(tmp_path, monkeypatch):
    from adaptive_agent_harness.runtime import wheel_payload

    audit = PersistentAttemptAudit(tmp_path / "audit.sqlite3")
    audit([{"kind": "START"}])
    save = wheel_payload.save_once

    def fail(path, body):
        if path.name == "audit-finalization.json":
            raise OSError("DISK_FULL_FIXTURE")
        return save(path, body)

    monkeypatch.setattr(wheel_payload, "save_once", fail)
    with pytest.raises(OSError):
        finalize_payload_audit(audit, tmp_path, {"session_id": "fixture"})
    proof = json.loads((tmp_path / "audit-finalization-write-failure.json").read_text())
    assert proof["status"] == "DRAIN_UNKNOWN" and proof["reason"] == "DISK_FULL_FIXTURE"
    with pytest.raises(ValueError, match="PUBLICATION_FAILED"):
        finalize_payload_audit(audit, tmp_path, {"session_id": "fixture"})


def test_exact_large_elf_length_streamed_with_bounded_memory_no_payload_write():
    from adaptive_agent_harness.porting.vision_packaging import _runtime_chunks

    class VirtualFixture:
        remaining = 438232064
        calls = 0

        def read(self, count):
            assert 0 < count <= 262144
            self.calls += 1
            size = min(count, self.remaining)
            self.remaining -= size
            return bytes(size)

    source = VirtualFixture()
    total = 0
    digest = hashlib.sha256()
    tracemalloc.start()
    for block in _runtime_chunks(source, 262144):
        total += len(block)
        digest.update(block)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert total == 438232064 and source.remaining == 0 and source.calls > 1600
    assert peak < 2 * 1024**2
    # Synthetic zero stream, never a model/library validation.
    assert digest.hexdigest() == "75b008b2a02b9fd839d52d20c398bfe0ca76ea5f8b520605c48eb08b7eba8c26"
    with pytest.raises(ValueError, match="CHUNK_BOUND"):
        list(_runtime_chunks(source, -1))


@pytest.mark.parametrize("terminal", ["verified", "missing", "wrong_binding"])
def test_failure_collector_binds_terminal_proof_to_independent_sqlite(tmp_path, terminal):
    from adaptive_agent_harness.runtime.wheel_payload import collect_payload_failure

    execution = tmp_path / "execution"
    execution.mkdir(mode=0o700)
    writer = PersistentAttemptAudit(execution / "audit.sqlite3")
    writer([{"kind": "START"}])
    scope = {"session_id": "fixture", "plan_sha256": "b" * 64, "environment_sha256": "c" * 64}
    binding = {"session_id": "fixture", "review_sha256": "a" * 64}
    if terminal == "missing":
        writer.finish_storage()
    else:
        finalize_payload_audit(
            writer,
            execution,
            {**binding, "session_id": "wrong"} if terminal == "wrong_binding" else binding,
        )
    evidence = {
        "review_sha256": "a" * 64,
        "first_failure": {"reason": "SYNTHETIC_STOP"},
        "process_cleanup": {"cleanup_verified": True},
        "helper_cleanup": [],
    }
    result = collect_payload_failure(execution, scope, evidence, tmp_path / "collection")
    body = json.loads(__import__("pathlib").Path(result["path"]).read_text())
    assert body["audit"]["queue_drain_confirmed"] is (terminal == "verified")
    assert not body["full_payload_integrity_verified"]
    assert body["first_failure"]["reason"] == "SYNTHETIC_STOP"


def test_normalizer_keeps_role_provenance_and_missing_role_unknown(tmp_path):
    from adaptive_agent_harness.runtime.resource_reassessment import payload_observations

    worker = tmp_path / "worker.json"
    supervisor = tmp_path / "supervisor.json"
    worker.write_text(json.dumps({"samples": [{"at": 1.0, "state": "IO_WAIT", "rss_bytes": 123}]}))
    supervisor.write_text(
        json.dumps(
            {"independent_observer": {"records": []}, "supervisor_observations": {"samples": []}}
        )
    )
    observations = payload_observations(worker, supervisor)
    assert len(observations) == 1 and observations[0].source == "WORKER"
    assert observations[0].process_state is None
    assert observations[0].evidence_sha256 == hashlib.sha256(worker.read_bytes()).hexdigest()


def test_evaluator_distinguishes_evaluable_and_unsupported_unknown(context):
    from adaptive_agent_harness.optimizer.evaluator import ExperimentEvaluator

    baseline, data, _ = context
    data = with_sources(data)
    evaluator = ExperimentEvaluator()
    assert (
        evaluator.evaluate_io_candidate(baseline, data).diagnostics["evaluation_classification"]
        == "EVALUABLE"
    )
    unsupported = baseline.model_copy(
        update={"controls": {**baseline.controls, "io_checkpoint_files": 32}}
    )
    assert (
        evaluator.evaluate_io_candidate(unsupported, data).diagnostics["evaluation_classification"]
        == "UNKNOWN"
    )


def test_sustained_memory_after_missing_role_remains_protected(context):
    _, data, _ = context
    data = with_sources(data, missing="WORKER")
    data = data.model_copy(
        update={"samples": tuple(r.model_copy(update={"memory_full": 11}) for r in data.samples)}
    )
    result = replay_materialization_wait(data, IOStrategy())
    assert result["classification"] == "POLICY_UNSAFE"
    assert result["reason"] == "EXISTING_SUSTAINED_MEMORY_PROTECTION"


def test_writer_close_error_cannot_claim_writer_exit(tmp_path):
    audit = PersistentAttemptAudit(tmp_path / "audit.sqlite3")
    audit([{"kind": "START"}])
    connection = audit.db

    class CloseFailure:
        def __getattr__(self, name):
            return getattr(connection, name)

        def close(self):
            raise OSError("SYNTHETIC_CLOSE_FAILED")

    audit.db = CloseFailure()
    try:
        proof = finalize_payload_audit(audit, tmp_path, {"session_id": "fixture"})
        assert proof["status"] == "DRAIN_UNKNOWN"
        assert proof["writer_exit_status"] == "UNKNOWN"
        assert proof["flush_result"]["close_error"]["reason"] == "SYNTHETIC_CLOSE_FAILED"
    finally:
        connection.close()
