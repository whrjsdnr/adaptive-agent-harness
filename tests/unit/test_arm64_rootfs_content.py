import hashlib
import io
from datetime import UTC, datetime, timedelta

import pytest
from tests.unit.test_credential_context import body

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.wheel_policy import (
    CredentialContentApproval,
    CredentialContentReview,
)
from adaptive_agent_harness.porting.wheel_policy import credential_matches, credential_scanner_hash
from adaptive_agent_harness.runtime.arm64_rootfs_tool import PydanticRootfsContentGate


def context():
    raw = body()
    review = CredentialContentReview(
        distribution="pydantic",
        version="2.13.5",
        wheel_sha256="a" * 64,
        member="pydantic/networks.py",
        member_sha256=hashlib.sha256(raw).hexdigest(),
        scanner_sha256=credential_scanner_hash(),
        matches=credential_matches(raw),
        classification="FALSE_POSITIVE",
        rationale="Offline fixture only",
        evidence_reference="fixture",
    )
    target = "opt/vision-runtime/pydantic/networks.py"
    row = {
        "archive": "fixture.zip",
        "member": "pydantic/networks.py",
        "bytes": len(raw),
        "sha256": review.member_sha256,
    }
    plan = {"entries": {target: {"sha256": review.member_sha256}}, "sources": {target: row}}
    mount = {
        "payload_target": "/opt/vision-runtime",
        "work_noexec": True,
        "uid": 65532,
        "gid": 65532,
    }
    environment = {
        "materialization_plan_sha256": content_hash(plan),
        "mount_contract_sha256": content_hash(mount),
    }
    pending = {
        "environment": environment,
        "mount_contract": mount,
        "environment_sha256": content_hash(environment),
        "materialization_plan_sha256": content_hash(plan),
        "review": review.model_dump(mode="json"),
        "review_sha256": content_hash(review.model_dump(mode="json")),
    }
    approval = CredentialContentApproval(
        approved_by="unit-fixture-only",
        decision="APPROVE",
        expires_at=datetime.now(UTC) + timedelta(minutes=2),
        review_sha256=pending["review_sha256"],
        environment_sha256=pending["environment_sha256"],
        risk_acknowledgement="Fixture, not live content approval",
    )
    return raw, plan, pending, approval, target, row


def test_existing_scanner_exact_content_grant_and_source_bytes():
    raw, plan, pending, approval, target, row = context()
    gate = PydanticRootfsContentGate(
        plan,
        pending["environment_sha256"],
        pending,
        approval=approval,
        read_archive=lambda *a: iter([(row["member"], io.BytesIO(raw))]),
    )
    gate(target, row)


def test_content_binding_samples_between_costly_plan_hashes(monkeypatch):
    """Large production plans must not hide a sequence of hashes from the guard."""
    from adaptive_agent_harness.runtime import arm64_rootfs_tool as tool

    raw, plan, pending, approval, target, row = context()
    elapsed = 0
    sampled = 0
    plan_hashes = 0

    def checked_hash(value):
        nonlocal elapsed, plan_hashes
        if value is plan:
            elapsed += 2
            plan_hashes += 1
        return content_hash(value)

    def check():
        nonlocal sampled
        if elapsed - sampled > 3:
            raise ValueError("ROOTFS_OBSERVATION_GAP")
        sampled = elapsed

    monkeypatch.setattr(tool, "content_hash", checked_hash)
    gate = tool.PydanticRootfsContentGate(
        plan,
        pending["environment_sha256"],
        pending,
        approval=approval,
        read_archive=lambda *a: iter([(row["member"], io.BytesIO(raw))]),
        check=check,
    )
    gate(target, row)
    assert sampled == 2 and plan_hashes == 1

    def fail():
        raise ValueError("ROOTFS_OBSERVATION_GAP")

    with pytest.raises(ValueError, match="ROOTFS_OBSERVATION_GAP"):
        tool.PydanticRootfsContentGate(
            plan,
            pending["environment_sha256"],
            pending,
            approval=approval,
            read_archive=lambda *a: iter(()),
            check=fail,
        )


@pytest.mark.parametrize(
    "attack", ["no_grant", "old_x86_env", "expired", "body", "plan", "source", "mount"]
)
def test_content_scope_cannot_be_inherited_or_replaced(attack):
    raw, plan, pending, approval, target, row = context()
    if attack == "no_grant":
        approval = None
    elif attack == "old_x86_env":
        approval = approval.model_copy(update={"environment_sha256": "c" * 64})
    elif attack == "expired":
        approval = approval.model_copy(
            update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
        )
    elif attack == "body":
        raw += b"\n"
    elif attack == "mount":
        pending["mount_contract"]["work_noexec"] = False
    elif attack == "plan":
        pending["materialization_plan_sha256"] = "f" * 64
    with pytest.raises(ValueError):
        gate = PydanticRootfsContentGate(
            plan,
            pending["environment_sha256"],
            pending,
            approval=approval,
            read_archive=lambda *a: iter([(row["member"], io.BytesIO(raw))]),
        )
        gate(target, {**row, "bytes": 0} if attack == "source" else row)
