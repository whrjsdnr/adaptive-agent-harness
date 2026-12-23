import hashlib
import io
import os
from datetime import UTC, datetime, timedelta

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.porting.arm64_materialization import (
    materialize_rootfs,
    validate_materialization_plan,
    verify_materialized_tree,
)


def plan(tmp_path):
    raw = b"fixture bytes"
    entries = {
        "usr": {"kind": "directory", "mode": 0o755, "uid": os.getuid(), "gid": os.getgid()},
        "usr/file": {
            "kind": "regular",
            "mode": 0o444,
            "uid": os.getuid(),
            "gid": os.getgid(),
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        },
        "alias": {
            "kind": "symlink",
            "target": "/usr/file",
            "mode": 0o777,
            "uid": os.getuid(),
            "gid": os.getgid(),
        },
    }
    source = {
        "usr/file": {
            "archive": "fixture.zip",
            "member": "file",
            "bytes": len(raw),
            "sha256": entries["usr/file"]["sha256"],
        }
    }
    return {
        "destination": str(tmp_path / "rootfs"),
        "entries": entries,
        "sources": source,
        "maximum_file_bytes": 1024,
        "maximum_total_bytes": 2048,
    }


def grant(subject):
    return IntegrationApproval(
        action=IntegrationAction.TOOL,
        subject_sha256=content_hash(subject),
        approved_by="unit-fixture-only",
        status="APPROVED",
        expires_at=datetime.now(UTC) + timedelta(minutes=2),
    )


def run(subject, *, raw=b"fixture bytes", approval=None, check=lambda: None):
    return materialize_rootfs(
        subject,
        approval or grant(subject),
        read_archive=lambda archive, selected: iter([("file", io.BytesIO(raw))]),
        check=check,
        inspect_content=lambda name, row: None,
    )


def test_real_fixture_bytes_modes_symlink_and_ownership(tmp_path):
    subject = plan(tmp_path)
    result = run(subject)
    assert result["verified_content_modes_links"] and result["ownership_verified"]
    assert not result["guest_runtime_verified"]
    assert os.readlink(tmp_path / "rootfs/alias") == "/usr/file"
    (tmp_path / "rootfs/usr/file").chmod(0o644)
    with pytest.raises(ValueError, match="KIND_OR_MODE"):
        verify_materialized_tree(tmp_path / "rootfs", subject)


@pytest.mark.parametrize("change", ["scope", "expiry", "requested"])
def test_approval_failure_creates_nothing(tmp_path, change):
    subject = plan(tmp_path)
    approval = grant(subject)
    data = approval.model_dump()
    data.update(
        {
            "scope": {"subject_sha256": "b" * 64},
            "expiry": {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
            "requested": {"status": "REQUESTED"},
        }[change]
    )
    with pytest.raises(ValueError, match="APPROVAL"):
        run(subject, approval=IntegrationApproval(**data))
    assert not (tmp_path / "rootfs").exists()


def test_policy_rejection_precedes_any_file_creation(tmp_path):
    subject = plan(tmp_path)

    def reject(*args):
        raise ValueError("CONTENT_BLOCKED")

    with pytest.raises(ValueError, match="CONTENT_BLOCKED"):
        materialize_rootfs(
            subject, grant(subject), read_archive=None, check=lambda: None, inspect_content=reject
        )
    assert not (tmp_path / "rootfs").exists()


@pytest.mark.parametrize("raw", [b"wrong bytes", b"fixture bytes extra"])
def test_bad_stream_is_preserved_not_reported_ready(tmp_path, raw):
    subject = plan(tmp_path)
    with pytest.raises(ValueError, match="STREAM"):
        run(subject, raw=raw)
    assert (tmp_path / "rootfs").exists()


def test_alias_parent_and_whiteout_destinations_rejected(tmp_path):
    subject = plan(tmp_path)
    subject["entries"]["usr"].update({"kind": "symlink", "target": "/outside"})
    with pytest.raises(ValueError, match="PARENT_ALIAS"):
        validate_materialization_plan(subject)
    subject = plan(tmp_path)
    subject["entries"][".wh.hidden"] = {"kind": "directory"}
    with pytest.raises(ValueError, match="PLAN_PATH"):
        validate_materialization_plan(subject)


def test_uid_mismatch_is_not_guest_ownership_verified(tmp_path):
    subject = plan(tmp_path)
    subject["entries"]["usr/file"]["uid"] = os.getuid() + 1
    result = run(subject)
    assert not result["ownership_verified"]
    assert len(result["ownership_differences"]) == 1


def test_existing_destination_and_extra_actual_paths_fail(tmp_path):
    subject = plan(tmp_path)
    run(subject)
    with pytest.raises(ValueError, match="NEW_ABSOLUTE"):
        run(subject)
    (tmp_path / "rootfs/extra").write_bytes(b"extra")
    with pytest.raises(ValueError, match="PATH_SET"):
        verify_materialized_tree(tmp_path / "rootfs", subject)


def test_parent_swap_cannot_redirect_writes(tmp_path):
    subject = plan(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    def source(*args):
        (tmp_path / "rootfs/usr").rmdir()
        (tmp_path / "rootfs/usr").symlink_to(outside, target_is_directory=True)
        yield "file", io.BytesIO(b"fixture bytes")

    with pytest.raises(OSError):
        materialize_rootfs(
            subject,
            grant(subject),
            read_archive=source,
            check=lambda: None,
            inspect_content=lambda *args: None,
        )
    assert not (outside / "file").exists()


def test_cycle_special_permissions_and_root_path_fail_closed(tmp_path):
    subject = plan(tmp_path)
    subject["entries"]["alias"]["target"] = "alias"
    with pytest.raises(ValueError, match="LINK_RESOLUTION"):
        validate_materialization_plan(subject)
    subject = plan(tmp_path)
    subject["entries"]["."] = {"kind": "directory", "mode": 0o755, "uid": 0, "gid": 0}
    with pytest.raises(ValueError, match="PLAN_PATH"):
        validate_materialization_plan(subject)
    subject = plan(tmp_path)
    subject["entries"]["usr/file"]["mode"] = 0o4755
    with pytest.raises(ValueError, match="PRIVILEGED_BITS"):
        run(subject)
    assert not (tmp_path / "rootfs").exists()
