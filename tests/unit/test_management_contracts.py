"""Central registry/view contracts; neither execution nor security authorization."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from adaptive_agent_harness.contracts import ResourceLimits
from adaptive_agent_harness.contracts.management import (
    HarnessRegistration,
    HarnessRegistryState,
    ManagedHarnessSnapshot,
    ManagedHostSnapshot,
)
from adaptive_agent_harness.contracts.reporting import ReportAuditEvent
from adaptive_agent_harness.contracts.scheduling import (
    HostReservationSnapshot,
    HostResourceAvailability,
)
from adaptive_agent_harness.contracts.security_report import AgentHealth, SecurityRisk

AT = datetime(2026, 10, 16, tzinfo=UTC)


def registration(**changes):
    return HarnessRegistration(
        **{
            **dict(
                harness_id=uuid4(),
                agent_id=uuid4(),
                host_id=uuid4(),
                resource_budget=ResourceLimits(cpu_cores=2.0, ram_bytes=1024),
                registered_at=AT,
            ),
            **changes,
        }
    )


def host_view():
    entry = registration()
    row = ManagedHarnessSnapshot(registration=entry, observed_at=AT, workflow_ids=())
    return ManagedHostSnapshot(
        host_id=entry.host_id,
        observed_at=AT,
        harnesses=(row,),
        resources=HostReservationSnapshot(
            configured_capacity=ResourceLimits(cpu_cores=4.0, ram_bytes=2048),
            host_profile_sha256=None,
            availability=HostResourceAvailability(),
            reservations={},
            reserved_cpu_cores=0,
            reserved_ram_bytes=0,
            max_concurrent=2,
        ),
        fifo_request_ids=(),
        state_counts={
            s: int(s == "UNKNOWN")
            for s in (
                "UNKNOWN",
                "QUEUED",
                "RESERVED",
                "STARTING",
                "RUNNING",
                "COMPLETED",
                "FAILED",
                "CANCELLED",
            )
        },
        risk_counts={s: int(s == "UNKNOWN") for s in SecurityRisk},
        health_counts={s: int(s == "UNKNOWN") for s in AgentHealth},
        freshness_counts={s: int(s == "UNKNOWN") for s in ("UNKNOWN", "FRESH", "STALE")},
        unknown_execution_harness_ids=(entry.harness_id,),
        unknown_security_harness_ids=(entry.harness_id,),
    )


def test_registration_registry_and_host_json_roundtrip():
    row = registration()
    registry = HarnessRegistryState(host_id=row.host_id, registrations=(row,))
    assert HarnessRegistryState.model_validate_json(registry.model_dump_json()) == registry
    status = host_view()
    assert ManagedHostSnapshot.model_validate_json(status.model_dump_json()) == status
    assert status.verification_status == "UNKNOWN" and not status.real_execution_authorized


@pytest.mark.parametrize("budget", [ResourceLimits(cpu_cores=2.0), ResourceLimits(ram_bytes=1024)])
def test_registration_requires_explicit_cpu_and_ram(budget):
    with pytest.raises(ValueError, match="EXPLICIT_REGISTRY_BUDGET"):
        registration(resource_budget=budget)


def test_cross_host_and_duplicate_registry_ids_blocked():
    row = registration()
    with pytest.raises(ValueError, match="SINGLE_HOST"):
        HarnessRegistryState(host_id=uuid4(), registrations=(row,))
    with pytest.raises(ValueError, match="DUPLICATE_HARNESS"):
        HarnessRegistryState(host_id=row.host_id, registrations=(row, row))


@pytest.mark.parametrize(
    "field,value",
    [
        ("execution_evidence", "MEASURED"),
        ("verification_status", "VERIFIED"),
        ("real_execution_authorized", True),
        ("credential", "not-a-credential"),
    ],
)
def test_mock_registration_cannot_claim_authority_or_accept_credential_fields(field, value):
    with pytest.raises(ValueError):
        registration(**{field: value})


def test_unobserved_security_cannot_be_elevated():
    row = host_view().harnesses[0]
    data = row.model_dump(mode="json")
    data["current_risk"] = "high"
    with pytest.raises(ValueError, match="MANAGED_SECURITY_STATE"):
        ManagedHarnessSnapshot.model_validate(data)


def test_host_counts_cannot_double_count_or_drop_unknown():
    data = host_view().model_dump(mode="json")
    data["risk_counts"]["UNKNOWN"] = 0
    data["risk_counts"]["high"] = 1
    with pytest.raises(ValueError, match="AGGREGATION_MISMATCH"):
        ManagedHostSnapshot.model_validate(data)
    data = host_view().model_dump(mode="json")
    del data["risk_counts"]["low"]
    with pytest.raises(ValueError, match="AGGREGATION_KEYS"):
        ManagedHostSnapshot.model_validate(data)


def test_unknown_index_and_resource_projection_must_match():
    data = host_view().model_dump(mode="json")
    data["unknown_execution_harness_ids"] = []
    with pytest.raises(ValueError, match="UNKNOWN_INDEX"):
        ManagedHostSnapshot.model_validate(data)
    data = host_view().harnesses[0].model_dump(mode="json")
    data["reservations"] = {
        str(uuid4()): ResourceLimits(cpu_cores=1.0, ram_bytes=512).model_dump(mode="json")
    }
    with pytest.raises(ValueError, match="UNSTARTED_REGISTRY"):
        ManagedHarnessSnapshot.model_validate(data)


def test_optional_registration_audit_fields_do_not_change_legacy_json():
    event = ReportAuditEvent(sequence=1, source_id=None, received_at=AT, code="RECOVERED")
    raw = event.model_dump_json()
    assert all(
        field not in raw for field in ("harness_id", "agent_id", "host_id", "registration_sha256")
    )
    assert ReportAuditEvent.model_validate_json(raw).model_dump_json() == raw
