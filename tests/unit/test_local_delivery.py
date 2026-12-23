"""Real local data transfer only, with no Agent, network or Docker execution."""

import hashlib
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.connections import (
    AuthenticationRequirement,
    ConnectionContract,
)
from adaptive_agent_harness.contracts.data import DataField, DataSchema, PipelineLimits
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.porting.local_bindings import LocalMemoryChannel, save_local_records


@pytest.fixture
def channel():
    schema = DataSchema(fields={"x": DataField(type="integer")})
    contract = ConnectionContract(
        connection_id=uuid4(),
        requirement_id=uuid4(),
        evidence_id="a" * 64,
        requirement_type="DATA_INPUT",
        requirement_status="DECLARED",
        connection_type="DATA_SOURCE",
        source_reference=known("resource://input", "fixture"),
        target_reference=known("target://input", "fixture"),
        required_capabilities=known(("READ",), "fixture"),
        authentication_requirement=AuthenticationRequirement(
            required=known(False, "fixture"), method=known("NONE", "fixture")
        ),
        data_schema_reference=known(content_hash(schema.model_dump(mode="json")), "fixture"),
        verification_status="PLANNED",
    )
    limits = PipelineLimits(buffer_records=1)
    subject = content_hash(
        {
            "connection": contract.model_dump(mode="json"),
            "schema": schema.model_dump(mode="json"),
            "limits": limits.model_dump(mode="json"),
        }
    )

    def grant(action, digest=subject):
        return IntegrationApproval(
            status="APPROVED",
            action=action,
            subject_sha256=digest,
            approved_by="unit fixture",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

    result = LocalMemoryChannel(
        contract,
        schema,
        limits,
        write_approval=grant(IntegrationAction.WRITE_DATA),
        read_approval=grant(IntegrationAction.READ_DATA),
    )
    return result, grant


def test_local_delivery_schema_provenance_and_backpressure(channel):
    pipe, _ = channel
    digest = pipe.put({"x": 4})
    with pytest.raises(ValueError, match="BACKPRESSURE_TIMEOUT"):
        pipe.put({"x": 5})
    result = pipe.get()
    assert result.value == {"x": 4} and result.payload_sha256 == digest
    assert result.source_id == pipe.source_id and result.sequence == 1
    assert pipe.metrics().buffer_peak_records == 1
    assert pipe.metrics().records == 1
    assert {m.name for m in pipe.metrics().metrics} == {"throughput", "supply_latency"}
    with pytest.raises(ValueError, match="FIELD_TYPE"):
        pipe.put({"x": True})


def test_close_wakes_waiter_and_drains(channel):
    pipe, _ = channel
    pipe.put({"x": 4})
    stopped = Event()
    errors = []

    def waiting():
        try:
            pipe.put({"x": 5}, timeout_seconds=5)
        except ValueError as error:
            errors.append(str(error))
        stopped.set()

    thread = Thread(target=waiting)
    thread.start()
    pipe.close()
    assert stopped.wait(1)
    thread.join()
    assert errors == ["PIPELINE_CLOSED"]
    assert pipe.get().value == {"x": 4}
    assert pipe.get() is None


def test_atomic_sink_is_exclusive_and_no_symlink(channel, tmp_path):
    pipe, grant = channel
    pipe.put({"x": 3})
    pipe.close()
    subject = content_hash(
        {
            "channel": pipe.subject_sha256,
            "root": str(tmp_path),
            "name": "output.jsonl",
            "max_bytes": 100,
        }
    )
    approval = grant(IntegrationAction.WRITE_DATA, subject)
    count, digest = save_local_records(
        pipe, tmp_path, "output.jsonl", approval=approval, max_bytes=100
    )
    assert count == 1
    assert digest == hashlib.sha256((tmp_path / "output.jsonl").read_bytes()).hexdigest()
    with pytest.raises(FileExistsError):
        save_local_records(pipe, tmp_path, "output.jsonl", approval=approval, max_bytes=100)
    assert not list(tmp_path.glob(".delivery-*"))


def test_unapproved_sink_does_not_consume(channel, tmp_path):
    pipe, grant = channel
    pipe.put({"x": 3})
    with pytest.raises(ValueError, match="APPROVAL_SCOPE"):
        save_local_records(
            pipe,
            tmp_path,
            "output.jsonl",
            approval=grant(IntegrationAction.WRITE_DATA),
            max_bytes=100,
        )
    assert pipe.get().value == {"x": 3}
    assert not list(tmp_path.iterdir())
