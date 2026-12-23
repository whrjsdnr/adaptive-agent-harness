"""Offline filesystem and guest lifetime fixtures, never compile or launch Docker."""

import hashlib
import os

import pytest
from tests.unit.test_camera_closure_runner import ELF_BYTES

from adaptive_agent_harness.porting import camera_runtime
from adaptive_agent_harness.runtime import camera_inventory


def artifact(root):
    root.chmod(0o700)
    p = root / "gz-camera"
    p.write_bytes(ELF_BYTES)
    p.chmod(0o755)
    return p, hashlib.sha256(ELF_BYTES).hexdigest()


def test_export_hash_permissions_and_preservation_after_scratch_loss(tmp_path):
    _, digest = artifact(tmp_path)
    scratch = {"gz-camera": ELF_BYTES}
    result = camera_runtime.validate_helper_export(tmp_path, digest, 4 * 1024**2)
    scratch.clear()  # Explicit fixture of ephemeral tmpfs lifetime, not Docker evidence.
    assert (tmp_path / "gz-camera").read_bytes() == ELF_BYTES
    assert result["host_sha256"] == result["guest_sha256"] and result["fsync_completed"]
    assert not result["runtime_verified"]


@pytest.mark.parametrize(
    "kind",
    ["symlink", "hardlink", "bad_mode", "root_mode", "wrong_hash", "too_large", "wrong_arch"],
)
def test_artifact_guards(tmp_path, kind):
    p, digest = artifact(tmp_path)
    maximum = 4 * 1024**2
    if kind == "symlink":
        p.rename(tmp_path / "other")
        p.symlink_to(tmp_path / "other")
    elif kind == "hardlink":
        os.link(p, tmp_path / "other")
    elif kind == "bad_mode":
        p.chmod(0o777)
    elif kind == "root_mode":
        tmp_path.chmod(0o755)
    elif kind == "wrong_hash":
        digest = "f" * 64
    elif kind == "too_large":
        maximum = 1
    elif kind == "wrong_arch":
        raw = bytearray(ELF_BYTES)
        raw[18:20] = b"\xb7\x00"
        p.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError):
        camera_runtime.validate_helper_export(tmp_path, digest, maximum)


def test_artifact_replacement_is_rejected(tmp_path, monkeypatch):
    p, digest = artifact(tmp_path)
    original = camera_runtime.read_regular

    def replace(*args, **kw):
        value = original(*args, **kw)
        p.rename(tmp_path / "old")
        p.write_bytes(ELF_BYTES)
        p.chmod(0o755)
        return value

    monkeypatch.setattr(camera_runtime, "read_regular", replace)
    with pytest.raises(ValueError, match="REPLACED"):
        camera_runtime.validate_helper_export(tmp_path, digest, 1024)


def test_owner_mismatch_is_rejected(tmp_path, monkeypatch):
    _, digest = artifact(tmp_path)
    monkeypatch.setattr(os, "getuid", lambda: 65532)
    with pytest.raises(ValueError, match="OWNERSHIP"):
        camera_runtime.validate_helper_export(tmp_path, digest, 1024)


def test_fsync_failure_never_returns_artifact_success(tmp_path, monkeypatch):
    _, digest = artifact(tmp_path)

    def fail(fd):
        raise OSError("fixture fsync failure")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="fsync failure"):
        camera_runtime.validate_helper_export(tmp_path, digest, 1024)


def test_missing_shared_library_is_preserved_without_runtime_success(tmp_path, monkeypatch):
    target, _ = artifact(tmp_path)

    def query(argv, timeout=5):
        if argv[0] == "/usr/bin/ldd":
            return {"exit_code": 1, "stdout": "libgz-transport13.so.13 => not found", "stderr": ""}
        return {"exit_code": 0, "stdout": "fixture ELF inspection", "stderr": ""}

    monkeypatch.setattr(camera_inventory, "query", query)
    result = camera_inventory.inspect_elf(target)
    assert result["elf"] and result["shared_resolution"]["exit_code"] == 1
    assert "not found" in result["shared_resolution"]["stdout"]
