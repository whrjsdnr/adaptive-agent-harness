"""Offline POSIX publication boundary; no compilation, mounts or container execution."""

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from tests.unit.test_camera_closure_runner import ELF_BYTES

from adaptive_agent_harness.porting.camera_runtime import (
    prepare_helper_output,
    validate_persistent_helper,
    verify_helper_output,
)
from adaptive_agent_harness.runtime import camera_inventory as guest


@pytest.fixture
def paths(tmp_path):
    parent = tmp_path / "review"
    parent.mkdir(mode=0o700)
    contract = prepare_helper_output(
        parent, str(uuid4()), guest_uid=os.geteuid(), guest_gid=os.getegid()
    )
    source = tmp_path / "work/gz-camera"
    source.parent.mkdir()
    source.write_bytes(ELF_BYTES)
    return source, Path(contract["root"]), contract


def publish(paths):
    source, root, contract = paths
    return guest.publish_helper_artifact(
        source, root, contract, hashlib.sha256(ELF_BYTES).hexdigest()
    )


def test_durable_bind_publication_survives_ephemeral_source_removal(paths):
    source, root, contract = paths
    proof = publish(paths)
    source.unlink()  # Explicit fixture of lost ephemeral input, not a real tmpfs mount.
    result = validate_persistent_helper(contract, proof)
    assert result["host_verified"] and result["host_sha256"] == proof["guest_sha256"]
    assert result["fsync_completed"] and proof["rename_noreplace"]
    assert not result["runtime_verified"] and (root / "gz-camera").stat().st_mode & 0o777 == 0o555
    assert not list(root.glob("*.part"))
    with pytest.raises(ValueError, match="NOT_EMPTY"):
        verify_helper_output(contract, require_empty=True)


@pytest.mark.parametrize(
    "case",
    [
        "source_symlink",
        "source_hardlink",
        "source_size",
        "source_arch",
        "output_mode",
        "output_symlink",
        "wrong_uid",
        "disk_space",
        "hash",
    ],
)
def test_source_output_identity_and_budget_guards(paths, monkeypatch, case):
    source, root, contract = paths
    digest = hashlib.sha256(ELF_BYTES).hexdigest()
    if case == "source_symlink":
        source.rename(source.with_name("other"))
        source.symlink_to(source.with_name("other"))
    elif case == "source_hardlink":
        os.link(source, source.with_name("other"))
    elif case == "source_size":
        source.write_bytes(ELF_BYTES + b"x")
        contract["maximum_bytes"] = 64
    elif case == "source_arch":
        raw = bytearray(ELF_BYTES)
        raw[18:20] = b"\xb7\x00"
        source.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
    elif case == "output_mode":
        root.chmod(0o755)
    elif case == "output_symlink":
        root.rename(root.with_name("other"))
        root.symlink_to(root.with_name("other"))
    elif case == "wrong_uid":
        contract["guest_uid"] += 1
    elif case == "disk_space":
        monkeypatch.setattr(os, "fstatvfs", lambda fd: SimpleNamespace(f_bavail=0, f_frsize=4096))
    elif case == "hash":
        digest = "f" * 64
    with pytest.raises((ValueError, OSError)):
        guest.publish_helper_artifact(source, root, contract, digest)
    assert not (root / "gz-camera").exists()


@pytest.mark.parametrize("stage", ["file_fsync", "directory_fsync", "rename"])
def test_durability_failures_never_acknowledge_and_keep_quarantine(paths, monkeypatch, stage):
    _, root, _ = paths
    if stage == "rename":

        def fail(*args):
            raise OSError("RENAME_FIXTURE")

        monkeypatch.setattr(guest, "rename_artifact_noreplace", fail)
    else:
        real = os.fsync
        calls = []

        def fail(fd):
            calls.append(fd)
            if len(calls) == (1 if stage == "file_fsync" else 2):
                raise OSError("FSYNC_FIXTURE")
            return real(fd)

        monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError):
        publish(paths)
    assert list(root.iterdir())  # No deletion of partial or uncertain published files.


def test_existing_final_is_never_overwritten(paths, monkeypatch):
    _, root, _ = paths
    rename = guest.rename_artifact_noreplace

    def race(fd, temporary, final):
        (root / final).write_bytes(b"EXISTING_USER_FILE")
        rename(fd, temporary, final)

    monkeypatch.setattr(guest, "rename_artifact_noreplace", race)
    with pytest.raises(FileExistsError):
        publish(paths)
    assert (root / "gz-camera").read_bytes() == b"EXISTING_USER_FILE"


def test_temporary_replacement_is_not_published_as_verified(paths, monkeypatch):
    _, root, _ = paths
    rename = guest.rename_artifact_noreplace

    def race(fd, temporary, final):
        (root / temporary).rename(root / "quarantine-original")
        (root / temporary).write_bytes(b"REPLACED")
        rename(fd, temporary, final)

    monkeypatch.setattr(guest, "rename_artifact_noreplace", race)
    with pytest.raises(ValueError, match="FINAL_REPLACED"):
        publish(paths)


def test_source_replacement_during_copy_is_detected(paths, monkeypatch):
    source, _, _ = paths
    real = os.read
    changed = []

    def race(fd, count):
        block = real(fd, count)
        if not changed:
            changed.append(True)
            source.rename(source.with_name("old"))
            source.write_bytes(ELF_BYTES)
        return block

    monkeypatch.setattr(os, "read", race)
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        publish(paths)


def test_host_sha_mismatch_after_publication(paths):
    _, root, contract = paths
    proof = publish(paths)
    target = root / "gz-camera"
    target.chmod(0o755)
    target.write_bytes(ELF_BYTES + b"tamper")
    target.chmod(0o555)
    with pytest.raises(ValueError, match="HOST_HASH"):
        validate_persistent_helper(contract, proof)


def test_final_hardlink_after_publication_is_rejected(paths):
    _, root, contract = paths
    proof = publish(paths)
    os.link(root / "gz-camera", root / "extra")
    with pytest.raises(ValueError):
        validate_persistent_helper(contract, proof)


def test_private_parent_cannot_be_relaxed(paths):
    _, _, contract = paths
    Path(contract["parent"]).chmod(0o755)
    with pytest.raises(ValueError, match="PARENT_IDENTITY"):
        verify_helper_output(contract)


def test_host_symlink_after_publication_is_rejected(paths):
    _, root, contract = paths
    proof = publish(paths)
    target = root / "gz-camera"
    target.rename(root / "quarantine")
    target.symlink_to(root / "quarantine")
    with pytest.raises(ValueError):
        validate_persistent_helper(contract, proof)


def test_guest_gid_mismatch_is_rejected(paths):
    _, _, contract = paths
    contract["guest_gid"] += 1
    with pytest.raises(ValueError, match="GUEST_IDENTITY"):
        publish(paths)


def persistent_completion_fixture(parent):
    """Fresh offline Audit + synthetic persistent ELF; no Docker or compilation."""
    import json
    import time

    from tests.unit.test_camera_audit_completion import event, queue

    parent.mkdir(mode=0o700)
    run_id = str(uuid4())
    contract = prepare_helper_output(parent, run_id, guest_uid=os.geteuid(), guest_gid=os.getegid())
    root = parent / "execution"
    root.mkdir(mode=0o700)
    writer = queue(root)
    acks = []
    try:
        for action in ("SESSION_OPEN", "INVOKE_TOOL", "TERMINATE_AGENT"):
            record = event(action)
            record["run_id"] = run_id
            acks.append(writer.commit_barrier(record, deadline=time.monotonic() + 5))
    finally:
        result = writer.finish(time.monotonic() + 5)
    source = root / "synthetic-source"
    source.write_bytes(ELF_BYTES)
    proof = guest.publish_helper_artifact(
        source, Path(contract["root"]), contract, hashlib.sha256(ELF_BYTES).hexdigest()
    )
    artifact = validate_persistent_helper(contract, proof)
    common = {
        "status": "PENDING_DURABILITY",
        "run_id": run_id,
        "session_id": "OFFLINE_ONLY",
        "scope_sha256": "a" * 64,
        "review_sha256": "b" * 64,
        "counts": {"fixture_only": 1},
        "critical_receipts": acks,
        "artifact_output_contract": contract,
        "audit_sha256": hashlib.sha256((root / "audit.sqlite3").read_bytes()).hexdigest(),
    }
    (root / "ledger.json").write_text(json.dumps(common))
    receipt = {
        **common,
        "audit": result,
        "ledger_sha256": hashlib.sha256((root / "ledger.json").read_bytes()).hexdigest(),
        "first_failure": None,
        "secondary_errors": [],
        "helper_export": artifact,
        "cleanup": {
            "removed": True,
            "owned_remaining": 0,
            "remaining_descendants": [],
            "foreign_container_ids_preserved": True,
        },
    }
    (root / "receipt.json").write_text(json.dumps(receipt))
    return root


def test_persistent_receipt_restoration_binds_retained_file(tmp_path):
    from adaptive_agent_harness.porting.camera_runtime import restore_camera_completion

    root = persistent_completion_fixture(tmp_path / "review")
    result = restore_camera_completion(root)
    assert result["verified"] and result["critical_events_verified"] == 3
    target = root.parent / "output/gz-camera"
    target.chmod(0o755)
    target.write_bytes(b"changed")
    target.chmod(0o555)
    with pytest.raises(ValueError):
        restore_camera_completion(root)
