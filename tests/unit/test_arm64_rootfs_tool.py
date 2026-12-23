import io
import json

import pytest
from tests.unit.test_arm64_materialization import grant, plan
from tests.unit.test_arm64_rootfs_session import policy

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.runtime_build_session import (
    PersistentAttemptAudit,
    verify_attempt_audit,
)
from adaptive_agent_harness.runtime.arm64_rootfs_tool import invoke_rootfs_tool
from adaptive_agent_harness.runtime.managed import implementation_hash
from adaptive_agent_harness.runtime.vision_standalone import Arm64RootfsAuthority


def setup(tmp_path):
    subject = plan(tmp_path)
    subject["implementation_sha256"] = implementation_hash()
    scope = policy(tmp_path).model_copy(
        update={
            "materialization_plan_sha256": content_hash(subject),
            "rootfs_manifest_sha256": content_hash(subject["entries"]),
        }
    )
    approval = grant(subject).model_copy(update={"review_sha256": scope.review_sha256})
    authority = Arm64RootfsAuthority(tmp_path / "ledger.sqlite", scope, create=True)
    sink = PersistentAttemptAudit(tmp_path / "audit.sqlite")
    return subject, approval, authority, sink


def test_existing_ledger_audit_receipt_restore_for_fixture(tmp_path):
    subject, approval, authority, sink = setup(tmp_path)
    try:
        result = invoke_rootfs_tool(
            authority,
            subject,
            approval,
            read_archive=lambda archive, selected: iter([("file", io.BytesIO(b"fixture bytes"))]),
            inspect_content=lambda name, row: None,
            check=lambda: None,
            audit=sink,
        )
        assert result["accepted"]
        assert authority.snapshot()["used"] == 1
        receipt = json.load(open(result["receipt"]))
        assert receipt["checkpoint"]["verified"] and not receipt["guest_execution"]
        assert verify_attempt_audit(tmp_path / "audit.sqlite", 2)["chain_verified"]
    finally:
        authority.close()


def test_integrity_failure_spends_attempt_halts_and_preserves_fixture(tmp_path):
    subject, approval, authority, sink = setup(tmp_path)
    try:
        with pytest.raises(ValueError, match="STREAM"):
            invoke_rootfs_tool(
                authority,
                subject,
                approval,
                read_archive=lambda archive, selected: iter([("file", io.BytesIO(b"bad"))]),
                inspect_content=lambda name, row: None,
                check=lambda: None,
                audit=sink,
            )
        state = authority.snapshot()
        assert state["halted"] and state["used"] == 1 and not state["pending"]
        assert (tmp_path / "rootfs").exists()
        assert sink.db is None
        receipt = json.load(open(next(tmp_path.glob("*.receipt.json"))))
        assert receipt["audit_failure_committed"] and receipt["audit_checkpoint"]["verified"]
        assert verify_attempt_audit(tmp_path / "audit.sqlite", 2)["chain_verified"]
    finally:
        authority.close()


def test_review_scope_mismatch_does_not_reserve(tmp_path):
    subject, approval, authority, sink = setup(tmp_path)
    try:
        approval = approval.model_copy(update={"review_sha256": "0" * 64})
        with pytest.raises(ValueError, match="SCOPE"):
            invoke_rootfs_tool(
                authority,
                subject,
                approval,
                read_archive=None,
                inspect_content=None,
                check=lambda: None,
                audit=sink,
            )
        assert authority.snapshot()["used"] == 0
        assert not (tmp_path / "rootfs").exists()
    finally:
        authority.close()


def test_projected_stage_content_layer_and_receipt_use_one_existing_reservation(tmp_path):
    import os
    import tarfile

    from tests.unit.test_arm64_rootfs_content import context

    from adaptive_agent_harness.porting.arm64_materialization import (
        derive_unprivileged_plan,
        guest_layer_subject,
    )

    raw, content_plan, pending, credential, target, row = context()
    original = plan(tmp_path)
    original["implementation_sha256"] = implementation_hash()
    for path in ["opt", "opt/vision-runtime", "opt/vision-runtime/pydantic"]:
        original["entries"][path] = {"kind": "directory", "mode": 0o755, "uid": 0, "gid": 0}
    original["entries"][target] = {
        "kind": "regular",
        "mode": 0o444,
        "uid": 0,
        "gid": 0,
        "sha256": row["sha256"],
        "size": row["bytes"],
    }
    original["sources"][target] = row
    derived = derive_unprivileged_plan(
        original,
        destination=tmp_path / "rootfs",
        host_uid=os.getuid(),
        host_gid=os.getgid(),
        implementation_sha256=implementation_hash(),
    )
    pending["materialization_plan_sha256"] = content_hash(derived)
    pending["environment"]["materialization_plan_sha256"] = content_hash(derived)
    pending["environment_sha256"] = content_hash(pending["environment"])
    credential = credential.model_copy(update={"environment_sha256": pending["environment_sha256"]})
    scope = policy(tmp_path).model_copy(
        update={
            "materialization_plan_sha256": content_hash(derived),
            "rootfs_manifest_sha256": content_hash(derived["entries"]),
            "environment_sha256": pending["environment_sha256"],
        }
    )
    authority = Arm64RootfsAuthority(tmp_path / "projected.sqlite", scope, create=True)
    approval = grant(derived).model_copy(update={"review_sha256": scope.review_sha256})
    layer_approval = approval.model_copy(
        update={"subject_sha256": guest_layer_subject(derived, tmp_path / "rootfs-layer.tar")}
    )
    sink = PersistentAttemptAudit(tmp_path / "projected-audit.sqlite")

    def archive(_, selected):
        for member in sorted(selected):
            yield member, io.BytesIO(raw if member == row["member"] else b"fixture bytes")

    try:
        result = invoke_rootfs_tool(
            authority,
            derived,
            approval,
            read_archive=archive,
            check=lambda: None,
            inspect_content=None,
            audit=sink,
            pending_content_review=pending,
            environment_sha256=pending["environment_sha256"],
            credential_approval=credential,
            guest_layer_approval=layer_approval,
        )
        assert result["accepted"] and authority.snapshot()["used"] == 1
        assert not result["result"]["guest_ownership_verified"]
        assert not result["result"]["guest_layer"]["guest_runtime_verified"]
        with tarfile.open(tmp_path / "rootfs-layer.tar") as layer:
            assert layer.getmember(target).uid == 0
            assert layer.extractfile(target).read() == raw
        assert verify_attempt_audit(tmp_path / "projected-audit.sqlite", 2)["chain_verified"]
    finally:
        authority.close()
