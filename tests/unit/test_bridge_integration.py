"""Lock, publication and installation boundaries. No network or package execution."""

import hashlib
import os
from datetime import UTC, datetime, timedelta

import pytest

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationApproval
from adaptive_agent_harness.porting.bridge_integration import (
    acquisition_plan,
    package_url,
    publish_deb_artifact,
    require_bridge_grants,
    verified_bridge_lock,
    verify_bridge_installed_delta,
    verify_deb_artifact,
)


def row(raw=b"fixture-deb"):
    return {
        "package": "fixture",
        "version": "1",
        "architecture": "amd64",
        "filename": "fixture_1_amd64.deb",
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "official_provider": "http://packages.ros.org/ros2/ubuntu",
        "repository_filename": "pool/main/f/fixture/fixture_1_amd64.deb",
        "metadata_authenticated": True,
    }


def control(_):
    return {"Package": "fixture", "Version": "1", "Architecture": "amd64"}


@pytest.fixture
def artifact(tmp_path):
    source = tmp_path / "quarantine"
    source.mkdir(mode=0o700)
    target = tmp_path / "debs"
    target.mkdir(mode=0o700)
    part = source / "part"
    part.write_bytes(b"fixture-deb")
    return part, target / row()["filename"]


def test_exact_url_and_budget(tmp_path):
    r = row()
    plan = acquisition_plan({"packages": [r]}, tmp_path)
    assert plan["requests_maximum"] == 1 and plan["download_bytes_maximum"] == r["size_bytes"]
    argv = plan["packages"][0]["argv"]
    assert "--location" not in argv and "--insecure" not in argv
    assert argv[argv.index("--retry") + 1] == "0" and argv[-1] == package_url(r)


@pytest.mark.parametrize(
    "field,value",
    [
        ("official_provider", "http://mirror.invalid"),
        ("repository_filename", "pool/../escape.deb"),
        ("repository_filename", "pool/main/other.deb"),
        ("metadata_authenticated", False),
    ],
)
def test_unreviewed_source_rejected(field, value):
    with pytest.raises(ValueError):
        package_url({**row(), field: value})


def test_wrong_lock_sha_rejected(tmp_path):
    p = tmp_path / "lock.json"
    p.write_text("{}")
    with pytest.raises(ValueError, match="SHA_CHANGED"):
        verified_bridge_lock(p, "a" * 64)


@pytest.mark.parametrize(
    "field,value", [("Version", "2"), ("Architecture", "arm64"), ("Package", "other")]
)
def test_control_must_match(artifact, field, value):
    with pytest.raises(ValueError, match="CONTROL_MISMATCH"):
        verify_deb_artifact(
            artifact[0], row(), control_reader=lambda p: {**control(p), field: value}
        )


@pytest.mark.parametrize("case", ["symlink", "hardlink", "size", "hash"])
def test_unsafe_or_changed_payload(artifact, case):
    source, _ = artifact
    if case == "symlink":
        link = source.with_name("link")
        link.symlink_to(source)
        source = link
    elif case == "hardlink":
        os.link(source, source.with_name("hardlink"))
    elif case == "size":
        source.write_bytes(b"short")
    else:
        source.write_bytes(b"changed-deb")
    with pytest.raises((ValueError, OSError)):
        verify_deb_artifact(source, row(), control_reader=control)


def test_durable_publication_keeps_partial(artifact):
    part, target = artifact
    proof = publish_deb_artifact(part, target, row(), control_reader=control)
    assert proof["file_and_directory_fsync"] and proof["published_noreplace"]
    assert (
        target.read_bytes() == part.read_bytes() == b"fixture-deb" and target.stat().st_nlink == 1
    )


def test_no_overwrite(artifact):
    part, target = artifact
    target.write_bytes(b"previous-evidence")
    with pytest.raises(FileExistsError):
        publish_deb_artifact(part, target, row(), control_reader=control)
    assert target.read_bytes() == b"previous-evidence"


@pytest.mark.parametrize("failure", ["fsync", "rename"])
def test_publication_failure_preserves_evidence(artifact, monkeypatch, failure):
    import adaptive_agent_harness.runtime.camera_inventory as inventory

    part, target = artifact

    def fail(*a):
        raise OSError("injected publication failure")

    if failure == "fsync":
        monkeypatch.setattr(os, "fsync", fail)
    else:
        monkeypatch.setattr(inventory, "rename_artifact_noreplace", fail)
    with pytest.raises(OSError):
        publish_deb_artifact(part, target, row(), control_reader=control)
    assert not target.exists() and part.read_bytes() == b"fixture-deb"


def status(name, version="1", arch="amd64"):
    return f"Package: {name}\nVersion: {version}\nArchitecture: {arch}\nStatus: install ok installed\n\n".encode()


def test_exact_install_delta():
    before = status("base")
    r = verify_bridge_installed_delta(before, before + status("fixture"), [row()])
    assert (r["before"], r["after"], r["upgrades"], r["removals"]) == (1, 2, 0, 0)


@pytest.mark.parametrize(
    "after",
    [
        status("base", "2") + status("fixture"),
        status("fixture"),
        status("base") + status("fixture") + status("extra"),
        status("base") + status("fixture", "1", "arm64"),
    ],
)
def test_delta_rejects_changes(after):
    with pytest.raises(ValueError):
        verify_bridge_installed_delta(status("base"), after, [row()])


def test_grants_require_exact_explicit_review():
    expiry = datetime.now(UTC) + timedelta(hours=1)
    scope = {"expires_at": expiry.isoformat()}
    review = {"scope": scope, "scope_sha256": content_hash(scope)}
    grants = [
        IntegrationApproval(
            action=a,
            subject_sha256=review["scope_sha256"],
            approved_by="fixture",
            expires_at=expiry,
            review_sha256="a" * 64,
        ).model_dump(mode="json")
        for a in [
            "SESSION_OPEN",
            "CONNECT_NETWORK",
            "INSTALL_ENVIRONMENT",
            "BUILD_IMAGE",
            "INVOKE_TOOL",
            "TERMINATE_AGENT",
        ]
    ]
    with pytest.raises(ValueError):
        require_bridge_grants(review, "a" * 64, grants)
    grants = [{**g, "status": "APPROVED"} for g in grants]
    with pytest.raises(ValueError, match="REVIEW_MISMATCH"):
        require_bridge_grants(review, "b" * 64, grants)
    require_bridge_grants(review, "a" * 64, grants)


def images():
    base = {
        "Id": "sha256:" + "1" * 64,
        "Architecture": "amd64",
        "RootFS": {"Layers": ["sha256:" + "3" * 64]},
        "Config": {
            "User": "65532:65532",
            "WorkingDir": "/work",
            "Entrypoint": None,
            "Cmd": None,
            "Env": ["PATH=/usr/bin", "LD_LIBRARY_PATH=/base"],
        },
    }
    derived = {
        **base,
        "Id": "sha256:" + "2" * 64,
        "Descriptor": {"digest": "sha256:" + "4" * 64},
        "RootFS": {"Layers": base["RootFS"]["Layers"] + ["sha256:" + "5" * 64]},
        "Config": {
            **base["Config"],
            "Env": ["PATH=/usr/bin", "LD_LIBRARY_PATH=/vendor:/base"],
            "Labels": {"org.adaptive-harness.bridge-integration": "run"},
        },
    }
    return base, derived


def test_derived_image_requires_local_lineage_and_runtime_identity():
    from adaptive_agent_harness.porting.bridge_integration import verify_derived_bridge_image

    base, derived = images()
    assert verify_derived_bridge_image(base, derived, "run", "/vendor:/base")[
        "base_layer_prefix_verified"
    ]


@pytest.mark.parametrize(
    "mutation", ["base_id", "lineage", "manifest", "user", "entrypoint", "owner", "environment"]
)
def test_derived_image_does_not_inherit_unproven_success(mutation):
    from adaptive_agent_harness.porting.bridge_integration import verify_derived_bridge_image

    base, d = images()
    if mutation == "base_id":
        d["Id"] = base["Id"]
    elif mutation == "lineage":
        d["RootFS"]["Layers"][0] = "sha256:" + "9" * 64
    elif mutation == "manifest":
        d.pop("Descriptor")
    elif mutation == "user":
        d["Config"]["User"] = "0:0"
    elif mutation == "entrypoint":
        d["Config"]["Entrypoint"] = ["/opt/harness/install.py"]
    elif mutation == "owner":
        d["Config"]["Labels"]["org.adaptive-harness.bridge-integration"] = "foreign"
    else:
        d["Config"]["Env"].append("UNREVIEWED=1")
    with pytest.raises(ValueError):
        verify_derived_bridge_image(base, d, "run", "/vendor:/base")


def install_result():
    from adaptive_agent_harness.porting.bridge_integration import verify_bridge_installed_delta

    before = status("base")
    after = before + status("fixture")
    return before, {
        "mode": "install",
        "installed_status": after.decode(),
        "installed_status_sha256": hashlib.sha256(after).hexdigest(),
        "delta": verify_bridge_installed_delta(before, after, [row()]),
        "preserved_runtime_files": 10,
    }


def test_install_result_requires_actual_full_delta():
    from adaptive_agent_harness.porting.bridge_integration import verify_install_stage_result

    before, result = install_result()
    assert verify_install_stage_result(result, before, [row()])["after"] == 2


@pytest.mark.parametrize(
    "mutation",
    ["import-only", "status-hash", "missing-status", "missing-preservation", "wrong-delta"],
)
def test_partial_or_failed_install_result_is_not_success(mutation):
    from adaptive_agent_harness.porting.bridge_integration import verify_install_stage_result

    before, result = install_result()
    if mutation == "import-only":
        result["mode"] = "import-preflight"
    elif mutation == "status-hash":
        result["installed_status_sha256"] = "0" * 64
    elif mutation == "missing-status":
        result.pop("installed_status")
    elif mutation == "missing-preservation":
        result["preserved_runtime_files"] = 0
    else:
        result["delta"]["after"] = 3
    with pytest.raises(ValueError):
        verify_install_stage_result(result, before, [row()])


def abi_result():
    return {
        "mode": "abi",
        "loader": "PASS",
        "help_exit_code": 0,
        "RMW_and_Image_CameraInfo": "rmw_fastrtps_cpp",
        "installed_status_sha256": "a" * 64,
        "libraries": [{"ELF_DT_NEEDED": "ELF64 X86-64", "ldd": "libc.so.6 => /lib/libc.so.6"}],
    }


def test_abi_result_must_match_installed_status():
    from adaptive_agent_harness.porting.bridge_integration import verify_abi_stage_result

    verify_abi_stage_result(abi_result(), "a" * 64)


@pytest.mark.parametrize(
    "mutation", ["mode", "loader", "exit", "rmw", "status", "libraries", "ELF", "missing-library"]
)
def test_abi_failure_never_becomes_runtime_verified(mutation):
    from adaptive_agent_harness.porting.bridge_integration import verify_abi_stage_result

    result = abi_result()
    if mutation == "mode":
        result["mode"] = "install"
    elif mutation == "loader":
        result["loader"] = "FAILED"
    elif mutation == "exit":
        result["help_exit_code"] = 1
    elif mutation == "rmw":
        result["RMW_and_Image_CameraInfo"] = "UNKNOWN"
    elif mutation == "status":
        result["installed_status_sha256"] = "b" * 64
    elif mutation == "libraries":
        result["libraries"] = []
    elif mutation == "ELF":
        result["libraries"][0]["ELF_DT_NEEDED"] = "ELF32 ARM"
    else:
        result["libraries"][0]["ldd"] = "libgz.so => not found"
    with pytest.raises(ValueError):
        verify_abi_stage_result(result, "a" * 64)
