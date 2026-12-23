"""Capability-scoped actual local metadata reads, no system management or network."""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts.base import content_hash, known
from adaptive_agent_harness.contracts.bindings import LocalToolCall
from adaptive_agent_harness.contracts.connections import (
    AuthenticationRequirement,
    ConnectionContract,
)
from adaptive_agent_harness.contracts.data import DataField, DataSchema
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.porting.local_tools import ArtifactResource, LocalReadOnlyTools


@pytest.fixture
def tools(tmp_path):
    raw = b"inert model metadata fixture"
    file = tmp_path / "fixture.dat"
    file.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    schema = DataSchema(
        fields={
            "artifact_sha256": DataField(type="string"),
            "artifact_bytes": DataField(type="integer"),
        }
    )
    connection = ConnectionContract(
        connection_id=uuid4(),
        requirement_id=uuid4(),
        evidence_id="a" * 64,
        requirement_type="MODEL_ARTIFACT",
        requirement_status="DECLARED",
        connection_type="MODEL_ARTIFACT",
        source_reference=known("resource://model", "fixture"),
        target_reference=known("artifact://model", "fixture"),
        required_capabilities=known(("METADATA",), "fixture"),
        authentication_requirement=AuthenticationRequirement(
            required=known(False, "fixture"), method=known("NONE", "fixture")
        ),
        data_schema_reference=known(content_hash(schema.model_dump(mode="json")), "fixture"),
        artifact_sha256=known(sha, "fixture"),
        verification_status="PLANNED",
    )
    call = LocalToolCall(
        connection=connection,
        operation="ARTIFACT_METADATA",
        resource_reference="resource://model",
        output_schema=schema,
    )
    approval = IntegrationApproval(
        status="APPROVED",
        action=IntegrationAction.TOOL,
        subject_sha256=call.digest,
        approved_by="unit fixture",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    executor = LocalReadOnlyTools(
        artifacts={"resource://model": ArtifactResource(tmp_path, file.name, sha, 100)}
    )
    return executor, call, approval, file, raw


def test_metadata_only_and_idempotent_audit(tools):
    executor, call, approval, file, raw = tools
    receipt = executor.invoke(call, approval)
    assert receipt.status == "OK" and receipt.artifact_bytes == len(raw)
    assert raw.decode() not in receipt.model_dump_json()
    assert file.read_bytes() == raw
    assert executor.invoke(call, approval) == receipt
    assert len(executor.audit()) == 1


def test_tool_tampering_and_symlink_blocked(tools):
    executor, call, approval, file, raw = tools
    file.unlink()
    file.symlink_to("/etc/hostname")
    assert executor.invoke(call, approval).status == "ERROR"
    assert raw.decode() not in executor.audit()[0].model_dump_json()


def test_tool_unapproved_timeout_change_and_expiry(tools):
    executor, call, approval, _, _ = tools
    with pytest.raises(ValueError, match="APPROVAL_SCOPE"):
        executor.invoke(call.model_copy(update={"timeout_seconds": 2}), approval)
    with pytest.raises(ValueError, match="EXPIRED"):
        executor.invoke(
            call,
            approval.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}),
        )
    assert not executor.audit()


def test_declared_service_status_does_not_become_observed_health(tools):
    executor, call, _, _, _ = tools
    schema = DataSchema(fields={"health": DataField(type="string")})
    connection = ConnectionContract.model_validate(
        {
            **call.connection.model_dump(),
            "connection_type": "SERVICE",
            "requirement_type": "EXTERNAL_SERVICE",
            "required_capabilities": known(("HEALTH",), "declared fixture"),
            "data_schema_reference": known(content_hash(schema.model_dump(mode="json")), "fixture"),
        }
    )
    health_call = LocalToolCall(
        connection=connection,
        operation="SERVICE_HEALTH",
        resource_reference=call.resource_reference,
        output_schema=schema,
    )
    executor.services[call.resource_reference] = True
    permit = IntegrationApproval(
        action="INVOKE_TOOL",
        subject_sha256=health_call.digest,
        status="APPROVED",
        approved_by="unit fixture",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    receipt = executor.invoke(health_call, permit)
    assert receipt.status == "UNKNOWN" and receipt.health == "UNKNOWN"
    assert receipt.declared_available is True
