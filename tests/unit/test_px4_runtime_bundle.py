"""Runtime gaps remain blocked even after a successful PX4 compile receipt."""

import hashlib
import os

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts.px4_runtime_bundle import PX4RuntimeBundle, PX4RuntimeFile
from adaptive_agent_harness.porting.px4_runtime_bundle import inspect_runtime_bundle


@pytest.fixture
def bundle(tmp_path):
    elf = bytearray(20)
    elf[:6] = b"\x7fELF\x02\x01"
    elf[16:18] = (3).to_bytes(2, "little")
    elf[18:20] = (62).to_bytes(2, "little")
    files = []
    for role, name in (
        ("PX4", "px4"),
        ("GAZEBO_PLUGIN", "libTestPlugin.so"),
        ("STARTUP", "rcS"),
        ("AIRFRAME", "4001_gz_x500"),
        ("WORLD", "default.sdf"),
        ("MODEL", "model.sdf"),
        ("XRCE_AGENT", "MicroXRCEAgent"),
        ("ROS2_TYPE_SUPPORT", "libtypesupport.so"),
    ):
        raw = (
            bytes(elf)
            if role in ("PX4", "GAZEBO_PLUGIN", "XRCE_AGENT", "ROS2_TYPE_SUPPORT")
            else b"fixture"
        )
        (tmp_path / name).write_bytes(raw)
        files.append(
            PX4RuntimeFile(
                role=role,
                root=tmp_path,
                relative_path=name,
                sha256=hashlib.sha256(raw).hexdigest(),
                size_bytes=len(raw),
            )
        )
    return PX4RuntimeBundle(
        installed_image_id="sha256:" + "a" * 64,
        build_receipt_sha256="b" * 64,
        firmware_commit="c" * 40,
        files=tuple(files),
        required_plugins=("libTestPlugin.so",),
    )


def test_complete_files_are_not_live_evidence_or_permission(bundle):
    result = inspect_runtime_bundle(bundle, owner_uid=os.getuid())
    assert result["status"] == "BLOCKED"
    assert "UNVERIFIED:runtime_image_inventory_verified" in result["blockers"]
    assert not result["execution_authority"]
    assert result["live_status"] == "NOT_RUN"


def test_supplied_observations_still_never_grant_execution(bundle):
    observed = bundle.model_copy(
        update={
            k: True
            for k in (
                "runtime_image_inventory_verified",
                "shared_libraries_verified",
                "xrce_2_4_3_verified",
                "ros2_jazzy_types_verified",
                "four_message_definitions_verified",
            )
        }
    )
    result = inspect_runtime_bundle(observed, owner_uid=os.getuid())
    assert result["status"] == "FILES_AND_DECLARATIONS_VALIDATED"
    assert not result["execution_authority"]
    assert result["live_status"] == "NOT_RUN"


@pytest.mark.parametrize(
    "role",
    ["GAZEBO_PLUGIN", "STARTUP", "AIRFRAME", "WORLD", "MODEL", "XRCE_AGENT", "ROS2_TYPE_SUPPORT"],
)
def test_missing_component_is_blocked(bundle, role):
    missing = bundle.model_copy(update={"files": tuple(f for f in bundle.files if f.role != role)})
    result = inspect_runtime_bundle(missing, owner_uid=os.getuid())
    assert result["status"] == "BLOCKED"
    assert any(role in b or "MISSING_PLUGIN" in b for b in result["blockers"])


def test_binary_tamper_rejected(bundle):
    entry = bundle.files[0]
    (entry.root / entry.relative_path).write_bytes(b"changed")
    with pytest.raises(ValueError, match="FILE_CHANGED"):
        inspect_runtime_bundle(bundle, owner_uid=os.getuid())


def test_missing_generated_alias_blocks_even_when_startup_role_exists(bundle):
    result = inspect_runtime_bundle(
        bundle, owner_uid=os.getuid(), required_startup_files=("rcS", "bin/px4-alias.sh")
    )
    assert "MISSING_STARTUP:bin/px4-alias.sh" in result["blockers"]
    assert "MISSING_STARTUP:rcS" not in result["blockers"]


@pytest.mark.parametrize("path", ["../alias", "/bin/alias", "", "."])
def test_required_startup_path_escape_rejected(bundle, path):
    with pytest.raises(ValueError, match="STARTUP_PATH_INVALID"):
        inspect_runtime_bundle(bundle, owner_uid=os.getuid(), required_startup_files=(path,))


def test_wrong_architecture_is_not_accepted(bundle):
    entry = bundle.files[0]
    path = entry.root / entry.relative_path
    raw = bytearray(path.read_bytes())
    raw[18:20] = (183).to_bytes(2, "little")
    path.write_bytes(raw)
    changed = entry.model_copy(update={"sha256": hashlib.sha256(raw).hexdigest()})
    arm = bundle.model_copy(update={"files": (changed, *bundle.files[1:])})
    with pytest.raises(ValueError, match="ELF_AMD64_REQUIRED"):
        inspect_runtime_bundle(arm, owner_uid=os.getuid())


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "missing", "owner"])
def test_unsafe_file_or_owner(bundle, kind):
    entry = bundle.files[0]
    path = entry.root / entry.relative_path
    if kind == "symlink":
        path.unlink()
        path.symlink_to(entry.root / "rcS")
    elif kind == "hardlink":
        os.link(path, entry.root / "alias")
    elif kind == "missing":
        path.unlink()
    with pytest.raises((ValueError, OSError)):
        inspect_runtime_bundle(bundle, owner_uid=os.getuid() + (kind == "owner"))


@pytest.mark.parametrize("relative", ["../outside", "/etc/passwd", "", "."])
def test_manifest_escape_rejected(bundle, relative):
    data = bundle.files[0].model_dump()
    data["relative_path"] = relative
    with pytest.raises(ValidationError):
        PX4RuntimeFile.model_validate(data)


def test_duplicate_file_rejected(bundle):
    data = bundle.model_dump()
    data["files"] += data["files"][:1]
    with pytest.raises(ValidationError, match="DUPLICATE"):
        PX4RuntimeBundle.model_validate(data)
