"""Read-only archive graph and no-staging config/pack boundaries; no Docker."""

import copy
import hashlib
import io
import os
import tarfile
import time

import pytest
from tests.unit.test_bridge_config_recovery import image as image_fixture

from adaptive_agent_harness.porting.local_oci import (
    bridge_archive_metadata,
    pack_bridge_archive_ranges,
    stage_oci_archive,
    verify_oci_archive_graph,
)
from adaptive_agent_harness.runtime.oci_io import OCIIOControl


@pytest.fixture
def archive(tmp_path):
    root, base, source = image_fixture.__wrapped__(tmp_path)
    path = tmp_path / "source.tar"
    with tarfile.open(path, "w") as tar:
        for file in sorted(root.rglob("*")):
            if file.is_file():
                tar.add(file, arcname=str(file.relative_to(root)), recursive=False)
    return path, base, source


def verify(archive):
    path, base, source = archive
    return verify_oci_archive_graph(
        path,
        hashlib.sha256(path.read_bytes()).hexdigest(),
        path.stat().st_size,
        source,
        base,
        deadline=time.monotonic() + 30,
        bytes_per_second=4 * 1024**2,
    )


def test_graph_config_and_output_round_trip_without_staging(archive, tmp_path):
    path, base, source = archive
    original = path.read_bytes()
    proof = verify(archive)
    assert proof["archive_graph_verified"] and proof["staged_layer_bytes"] == 0
    meta = bridge_archive_metadata(proof, base, "run", "aah-ros-gz-bridge:run", "/vendor:/base")
    assert meta["runtime_config"]["Entrypoint"] is None and meta["runtime_config"]["Cmd"] is None
    assert meta["rootfs_diff_ids"] == source["RootFS"]["Layers"]
    ctrl = OCIIOControl(
        deadline=time.monotonic() + 30,
        observe=lambda: None,
        sample=lambda: {},
        bytes_per_second=8 * 1024**2,
    )
    output = tmp_path / "repaired.tar"
    packed = pack_bridge_archive_ranges(proof, meta, output, io_control=ctrl)
    assert (
        packed["staging_copy_bytes"]
        == packed["decompressed_bytes"]
        == packed["intermediate_layer_copies"]
        == 0
    )
    assert packed["archive_sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
    actual = stage_oci_archive(
        output,
        tmp_path / "verification-only-fixture",
        meta["manifest_digest"],
        deadline=time.monotonic() + 30,
    )
    assert actual["rootfs_diff_ids"] == source["RootFS"]["Layers"]
    assert path.read_bytes() == original
    with pytest.raises(FileExistsError):
        pack_bridge_archive_ranges(proof, meta, output, io_control=ctrl)


@pytest.mark.parametrize(
    "change", ["archive-sha", "archive-size", "source-rootfs", "base-prefix", "config-source"]
)
def test_wrong_evidence_rejected(archive, change):
    path, base, source = archive
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    size = path.stat().st_size
    if change == "archive-sha":
        sha = "f" * 64
    elif change == "archive-size":
        size += 1
    elif change == "source-rootfs":
        source["RootFS"]["Layers"] = ["sha256:" + "f" * 64] * 2
    elif change == "base-prefix":
        base["RootFS"]["Layers"] = ["sha256:" + "f" * 64]
    else:
        source["Config"]["User"] = "0:0"
    with pytest.raises(ValueError):
        verify_oci_archive_graph(path, sha, size, source, base, deadline=time.monotonic() + 30)


@pytest.mark.parametrize("change", ["replace", "symlink", "hardlink", "modify"])
def test_held_archive_identity_cannot_be_reused_after_change(archive, tmp_path, change):
    path, base, _ = archive
    proof = verify(archive)
    if change == "replace":
        raw = path.read_bytes()
        path.unlink()
        path.write_bytes(raw)
    elif change == "symlink":
        path.rename(tmp_path / "other")
        path.symlink_to(tmp_path / "other")
    elif change == "hardlink":
        os.link(path, tmp_path / "other")
    else:
        with path.open("ab") as f:
            f.write(b"changed")
    with pytest.raises((ValueError, OSError)):
        bridge_archive_metadata(proof, base, "run", "aah-ros-gz-bridge:run", "/vendor:/base")


def test_layer_changes_never_pack(archive, tmp_path):
    proof = verify(archive)
    _, base, _ = archive
    meta = bridge_archive_metadata(proof, base, "run", "aah-ros-gz-bridge:run", "/vendor:/base")
    meta["layers"] = copy.deepcopy(meta["layers"])
    meta["layers"][0]["size"] += 1
    ctrl = OCIIOControl(deadline=time.monotonic() + 30, observe=lambda: None, sample=lambda: {})
    with pytest.raises(ValueError, match="LAYER_CHANGED"):
        pack_bridge_archive_ranges(proof, meta, tmp_path / "bad", io_control=ctrl)
    assert not (tmp_path / "bad").exists()


def test_corrupt_blob_rejected_even_with_new_archive_hash(archive):
    path, _, _ = archive
    proof = verify(archive)
    first = proof["blob_ranges"][proof["manifest"]["layers"][0]["digest"][7:]]
    with path.open("r+b") as f:
        f.seek(first["offset"])
        f.write(b"X")
    with pytest.raises(ValueError, match="HASH_OR_SIZE"):
        verify(archive)


def test_malicious_tar_path_rejected(archive):
    path, _, _ = archive
    with tarfile.open(path, "a") as tar:
        entry = tarfile.TarInfo("../escape")
        entry.size = 1
        tar.addfile(entry, io.BytesIO(b"x"))
    with pytest.raises(ValueError, match="HASH_OR_SIZE"):
        verify(archive)


def test_future_pressure_duration_candidate_never_reclassifies_stop():
    from adaptive_agent_harness.runtime.oci_io import assess_staging_pressure_window

    def sample(t, psi=10.71, **changes):
        return {
            "monotonic_seconds": t,
            "memory_full_avg10": psi,
            "available_bytes": 8 * 1024**3,
            "swap_used_bytes": 0,
            "oom_kill_count": 0,
            **changes,
        }

    assert (
        assess_staging_pressure_window([sample(0)])["assessment"] == "INSUFFICIENT_WINDOW_UNKNOWN"
    )
    sustained = assess_staging_pressure_window([sample(0), sample(1), sample(2)])
    assert sustained["assessment"] == "SUSTAINED_PRESSURE" and not sustained["enforced"]
    assert (
        assess_staging_pressure_window([sample(0), sample(1, 0)])["assessment"] == "BELOW_THRESHOLD"
    )
    assert (
        assess_staging_pressure_window([sample(0), sample(4)])["assessment"]
        == "INSUFFICIENT_WINDOW_UNKNOWN"
    )
    for changes in [
        {"available_bytes": 512 * 1024**2},
        {"oom_kill_count": 1},
        {"swap_used_bytes": 1024**3},
    ]:
        assert (
            assess_staging_pressure_window([sample(0), sample(1, **changes)])["assessment"]
            == "IMMEDIATE_PROTECTION"
        )
    with pytest.raises(ValueError):
        assess_staging_pressure_window([sample(0)], threshold=11)


@pytest.mark.parametrize("mutation", ["config", "manifest", "extra-path"])
def test_modified_metadata_never_writes_output(archive, tmp_path, mutation):
    proof = verify(archive)
    _, base, _ = archive
    meta = bridge_archive_metadata(proof, base, "run", "aah-ros-gz-bridge:run", "/vendor:/base")
    if mutation == "extra-path":
        meta["files"]["../escape"] = "x"
    else:
        meta["files"]["blobs/sha256/" + meta[mutation + "_digest"][7:]] += " "
    ctrl = OCIIOControl(deadline=time.monotonic() + 30, observe=lambda: None, sample=lambda: {})
    with pytest.raises(ValueError, match="METADATA"):
        pack_bridge_archive_ranges(proof, meta, tmp_path / "bad-output", io_control=ctrl)
    assert not (tmp_path / "bad-output").exists()


@pytest.mark.parametrize("failure", ["fsync", "pressure", "range"])
def test_failed_pack_never_returns_success_and_closes_source(
    archive, tmp_path, monkeypatch, failure
):
    proof = verify(archive)
    path, base, _ = archive
    before = path.read_bytes()
    meta = bridge_archive_metadata(proof, base, "run", "aah-ros-gz-bridge:run", "/vendor:/base")

    def observe():
        if failure == "pressure":
            raise RuntimeError("HOST_MEMORY_PRESSURE")

    if failure == "fsync":

        def fail(_):
            raise OSError("fsync fixture")

        monkeypatch.setattr(os, "fsync", fail)
    if failure == "range":
        proof["blob_ranges"][meta["layers"][0]["digest"][7:]]["offset"] += 1
    ctrl = OCIIOControl(
        deadline=time.monotonic() + 30,
        observe=observe,
        sample=lambda: {},
        bytes_per_second=8 * 1024**2,
    )
    with pytest.raises((OSError, RuntimeError, ValueError)):
        pack_bridge_archive_ranges(
            proof, meta, tmp_path / "partial-unverified.tar", io_control=ctrl
        )
    assert path.read_bytes() == before
