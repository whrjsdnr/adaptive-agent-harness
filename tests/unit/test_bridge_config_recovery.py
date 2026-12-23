"""Config-only image repair must preserve installed layers and all Base runtime settings."""

import copy
import hashlib
import json
import tarfile
import time

import pytest

from adaptive_agent_harness.porting.bridge_integration import (
    bridge_runtime_config,
    verify_derived_bridge_image,
)
from adaptive_agent_harness.porting.local_oci import (
    pack_repaired_oci_layout,
    repair_bridge_layout_config,
    stage_oci_archive,
)
from adaptive_agent_harness.runtime.oci_io import OCIIOControl


def blob(root, data):
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    digest = hashlib.sha256(raw).hexdigest()
    (root / "blobs/sha256" / digest).write_bytes(raw)
    return {"digest": "sha256:" + digest, "size": len(raw)}


@pytest.fixture
def image(tmp_path):
    root = tmp_path / "layout"
    (root / "blobs/sha256").mkdir(parents=True)
    base_config = {
        "User": "65532:65532",
        "WorkingDir": "/work",
        "Entrypoint": None,
        "Cmd": None,
        "Env": ["PATH=/usr/bin", "PYTHONSAFEPATH=1", "LD_LIBRARY_PATH=/base"],
        "Labels": {"keep": "label"},
        "StopSignal": "SIGTERM",
        "Healthcheck": {"Test": ["CMD", "health"]},
        "ExposedPorts": {"8000/tcp": {}},
        "Volumes": {"/data": {}},
        "ArgsEscaped": True,
    }
    layers = [blob(root, b"base-layer"), blob(root, b"installed-thirteen-packages")]
    for layer in layers:
        layer["mediaType"] = "application/vnd.oci.image.layer.v1.tar"
    diff_ids = [x["digest"] for x in layers]
    bad_config = copy.deepcopy(base_config)
    bad_config.update(
        {
            "Entrypoint": ["/usr/bin/python3"],
            "Cmd": ["install"],
            "Env": ["PATH=/usr/bin", "PYTHONSAFEPATH=1", "LD_LIBRARY_PATH=/vendor:/base"],
            "Labels": {"keep": "label", "org.adaptive-harness.bridge-integration": "old"},
        }
    )
    config = {
        "architecture": "amd64",
        "os": "linux",
        "config": bad_config,
        "rootfs": {"type": "layers", "diff_ids": diff_ids},
        "history": [{"created_by": "base"}, {"created_by": "install"}],
    }
    cd = blob(root, config)
    cd["mediaType"] = "application/vnd.oci.image.config.v1+json"
    md = blob(
        root,
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": cd,
            "layers": layers,
        },
    )
    md["mediaType"] = "application/vnd.oci.image.manifest.v1+json"
    (root / "oci-layout").write_text(json.dumps({"imageLayoutVersion": "1.0.0"}))
    (root / "index.json").write_text(json.dumps({"schemaVersion": 2, "manifests": [md]}))
    base = {
        "Id": "sha256:" + "a" * 64,
        "Architecture": "amd64",
        "Os": "linux",
        "RootFS": {"Type": "layers", "Layers": diff_ids[:-1]},
        "Config": base_config,
    }
    source = {
        "Id": md["digest"],
        "Descriptor": md,
        "Architecture": "amd64",
        "Os": "linux",
        "RootFS": {"Type": "layers", "Layers": diff_ids},
        "Config": bad_config,
    }
    return root, base, source


def repair(image):
    root, base, source = image
    return repair_bridge_layout_config(
        root,
        source,
        base,
        "new",
        "/vendor:/base",
        "aah-ros-gz-bridge:new",
        deadline=time.monotonic() + 30,
    )


def test_metadata_only_repair_and_streamed_archive(image, tmp_path):
    root, base, source = image
    old_layers = {p.name: p.read_bytes() for p in (root / "blobs/sha256").iterdir()}
    proof = repair(image)
    assert proof["rootfs_diff_ids"] == source["RootFS"]["Layers"]
    assert (
        proof["layer_bytes_changed"]
        == proof["new_filesystem_layers"]
        == proof["installation_invocations"]
        == 0
    )
    assert proof["manifest_digest"] != source["Descriptor"]["digest"]
    assert proof["runtime_config"]["Entrypoint"] is None and proof["runtime_config"]["Cmd"] is None
    for key in [
        "User",
        "WorkingDir",
        "StopSignal",
        "Healthcheck",
        "ExposedPorts",
        "Volumes",
        "ArgsEscaped",
    ]:
        assert proof["runtime_config"][key] == base["Config"][key]
    assert proof["runtime_config"]["Labels"]["keep"] == "label"
    assert all(
        (root / "blobs/sha256" / name).read_bytes() == raw for name, raw in old_layers.items()
    )
    derived = {
        **source,
        "Id": proof["manifest_digest"],
        "Descriptor": {"digest": proof["manifest_digest"]},
        "Config": proof["runtime_config"],
    }
    assert verify_derived_bridge_image(base, derived, "new", "/vendor:/base")[
        "runtime_configuration_restored"
    ]
    io = OCIIOControl(
        deadline=time.monotonic() + 30,
        observe=lambda: None,
        bytes_per_second=8 * 1024**2,
        sample=lambda: {},
    )
    output = tmp_path / "repaired.tar"
    pack_repaired_oci_layout(
        root, output, proof["manifest_digest"], deadline=io.deadline, io_control=io
    )
    with tarfile.open(output) as tar:
        names = tar.getnames()
        assert "source-index.json" not in names and "manifest.json" not in names
    staged = tmp_path / "restaged"
    actual = stage_oci_archive(
        output, staged, proof["manifest_digest"], deadline=io.deadline, io_control=io
    )
    assert actual["rootfs_diff_ids"] == source["RootFS"]["Layers"]
    assert (
        json.loads((staged / "index.json").read_text())["manifests"][0]["annotations"][
            "org.opencontainers.image.ref.name"
        ]
        == "aah-ros-gz-bridge:new"
    )
    with pytest.raises(FileExistsError):
        pack_repaired_oci_layout(
            root, output, proof["manifest_digest"], deadline=io.deadline, io_control=io
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("Entrypoint", ["/usr/bin/python3"]),
        ("Cmd", ["install"]),
        ("User", "0:0"),
        ("WorkingDir", "/tmp"),
        ("Healthcheck", None),
        ("StopSignal", "SIGKILL"),
        ("ExposedPorts", {}),
        ("Volumes", {}),
        ("Labels", {"org.adaptive-harness.bridge-integration": "new"}),
        ("Unexpected", "value"),
    ],
)
def test_all_unreviewed_runtime_settings_rejected(image, field, value):
    root, base, source = image
    config = bridge_runtime_config(base, "new", "/vendor:/base")
    config[field] = value
    derived = {**source, "Id": "sha256:" + "b" * 64, "Config": config}
    with pytest.raises(ValueError):
        verify_derived_bridge_image(base, derived, "new", "/vendor:/base")


@pytest.mark.parametrize(
    "mutation", ["layer", "config", "source-config", "architecture", "OS", "lineage", "missing"]
)
def test_source_graph_or_evidence_mismatch_rejected(image, mutation):
    root, base, source = image
    manifest = json.loads((root / "blobs/sha256" / source["Id"][7:]).read_bytes())
    if mutation in ["layer", "config"]:
        desc = manifest["layers"][1] if mutation == "layer" else manifest["config"]
        (root / "blobs/sha256" / desc["digest"][7:]).write_bytes(b"corrupt")
    elif mutation == "source-config":
        source["Config"]["Cmd"] = ["unexpected"]
    elif mutation == "architecture":
        source["Architecture"] = "arm64"
    elif mutation == "OS":
        source["Os"] = "windows"
    elif mutation == "missing":
        (root / "index.json").unlink()
    else:
        base["RootFS"]["Layers"] = ["sha256:" + "f" * 64]
    with pytest.raises((ValueError, FileNotFoundError)):
        repair(image)


def test_bounded_io_failure_leaves_partial_unaccepted(image, tmp_path):
    proof = repair(image)
    root, _, _ = image

    def stop():
        raise RuntimeError("AUDIT_OR_PRESSURE")

    io = OCIIOControl(deadline=time.monotonic() + 30, observe=stop, sample=lambda: {})
    with pytest.raises(RuntimeError, match="AUDIT_OR_PRESSURE"):
        pack_repaired_oci_layout(
            root,
            tmp_path / "partial",
            proof["manifest_digest"],
            deadline=io.deadline,
            io_control=io,
        )
    assert not (tmp_path / "partial").exists()


def test_graph_symlink_rejected(image, tmp_path):
    root, _, source = image
    victim = root / "blobs/sha256" / source["Id"][7:]
    raw = victim.read_bytes()
    victim.unlink()
    other = tmp_path / "outside"
    other.write_bytes(raw)
    victim.symlink_to(other)
    with pytest.raises(ValueError):
        repair(image)


def test_duplicate_environment_rejected(image):
    _, base, _ = image
    base["Config"]["Env"].append("PATH=/evil")
    with pytest.raises(ValueError, match="AMBIGUOUS"):
        bridge_runtime_config(base, "run", "/vendor:/base")


def test_source_null_and_empty_commands_are_semantically_equivalent(image):
    _, base, source = image
    config = bridge_runtime_config(base, "new", "/vendor:/base")
    config.update(Entrypoint=[], Cmd=[])
    derived = {**source, "Config": config, "Id": "sha256:" + "b" * 64}
    verify_derived_bridge_image(base, derived, "new", "/vendor:/base")


def test_hardlinked_blob_is_rejected(image, tmp_path):
    import os

    root, _, source = image
    os.link(root / "blobs/sha256" / source["Id"][7:], tmp_path / "other-link")
    with pytest.raises(ValueError, match="IDENTITY"):
        repair(image)


def test_metadata_fsync_failure_never_accepts_image(image, monkeypatch):
    import os

    def fail(_):
        raise OSError("fsync fixture")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="fsync fixture"):
        repair(image)


def test_source_digest_mismatch_rejected(image):
    _, _, source = image
    source["Descriptor"]["digest"] = "sha256:" + "e" * 64
    with pytest.raises(ValueError, match="DIGEST"):
        repair(image)


def test_managed_and_balanced_pressure_thresholds_unchanged():
    from adaptive_agent_harness.contracts.buildkit_watchdog import (
        BridgeConfigRecoveryWatchdogPolicy,
        BuildKitWatchdogPolicy,
        DevTestBuildKitWatchdogPolicy,
    )

    managed = BuildKitWatchdogPolicy()
    balanced = DevTestBuildKitWatchdogPolicy()
    recovery = BridgeConfigRecoveryWatchdogPolicy()
    assert managed.total_seconds == 900 and managed.audit_writer_stall_seconds == 5
    assert managed.maximum_memory_full_avg10 == 5
    for key in [
        "maximum_memory_full_avg10",
        "maximum_memory_some_avg10",
        "minimum_available_bytes",
        "maximum_swap_growth_bytes",
        "audit_writer_stall_seconds",
        "audit_queue_capacity",
    ]:
        assert getattr(recovery, key) == getattr(balanced, key)
    assert recovery.total_seconds == 2700 and recovery.maximum_memory_full_avg10 == 10
