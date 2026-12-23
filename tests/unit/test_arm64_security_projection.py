import os
from copy import deepcopy
from pathlib import Path

import pytest
from tests.unit.test_arm64_materialization import plan, run

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.porting.arm64_materialization import (
    derive_unprivileged_plan,
    validate_materialization_plan,
)


def projected(tmp_path):
    original = plan(tmp_path)
    original["entries"]["usr/file"].update(mode=0o4755, uid=0, gid=42)
    original["entries"]["usr"].update(mode=0o2775, uid=0, gid=8)
    return original, derive_unprivileged_plan(
        original,
        destination=tmp_path / "derived",
        host_uid=os.getuid(),
        host_gid=os.getgid(),
        implementation_sha256="a" * 64,
    )


def test_exact_derivation_preserves_source_bytes_and_base(tmp_path):
    original = plan(tmp_path)
    original["entries"]["usr/file"].update(mode=0o4755, uid=0, gid=42)
    saved = deepcopy(original)
    derived = derive_unprivileged_plan(
        original,
        destination=tmp_path / "derived",
        host_uid=os.getuid(),
        host_gid=os.getgid(),
        implementation_sha256="a" * 64,
    )
    assert original == saved and not Path(derived["destination"]).exists()
    assert derived["guest_entries"]["usr/file"] == {**saved["entries"]["usr/file"], "mode": 0o755}
    assert derived["security_projection"]["source_manifest_sha256"] == content_hash(
        saved["entries"]
    )
    result = run(derived)
    assert result["ownership_verified"] and result["verified_content_modes_links"]
    assert not result["guest_ownership_verified"] and not result["guest_runtime_verified"]
    assert (tmp_path / "derived/usr/file").stat().st_mode & 0o6000 == 0


@pytest.mark.parametrize("attack", ["sha", "mode", "owner", "removed", "new_privilege"])
def test_projection_cannot_broaden_permission_or_byte_changes(tmp_path, attack):
    original, derived = projected(tmp_path)
    if attack == "sha":
        derived["guest_entries"]["usr/file"]["sha256"] = "f" * 64
    elif attack == "mode":
        derived["security_projection"]["changes"][0]["after_mode"] = 0o777
    elif attack == "owner":
        derived["entries"]["usr/file"]["uid"] = 0
    elif attack == "removed":
        derived["security_projection"]["changes"].pop()
    else:
        derived["guest_entries"]["usr/file"]["mode"] |= 0o4000
    with pytest.raises(ValueError, match="PROJECTION|MANIFEST"):
        validate_materialization_plan(derived)
    assert original["entries"]["usr/file"]["mode"] == 0o4755


def test_root_owner_and_host_uid_change_fail_before_writing(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="UNPRIVILEGED"):
        derive_unprivileged_plan(
            plan(tmp_path),
            destination=tmp_path / "x",
            host_uid=0,
            host_gid=0,
            implementation_sha256="a" * 64,
        )
    _, derived = projected(tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    with pytest.raises(ValueError, match="HOST_OWNER_CHANGED"):
        run(derived)
    assert not Path(derived["destination"]).exists()


def test_unexpected_file_capability_is_not_ignored(tmp_path, monkeypatch):
    _, derived = projected(tmp_path)
    monkeypatch.setattr(os, "listxattr", lambda *a, **kw: ["security.capability"])
    with pytest.raises(ValueError, match="FILE_CAPABILITY"):
        run(derived)


def test_inert_guest_layer_preserves_exact_guest_metadata_without_chown(tmp_path):
    import tarfile

    from tests.unit.test_arm64_materialization import grant

    from adaptive_agent_harness.porting.arm64_materialization import (
        guest_layer_subject,
        write_guest_layer,
    )

    _, derived = projected(tmp_path)
    run(derived)
    output = tmp_path / "guest-layer.tar"
    approval = grant(derived).model_copy(
        update={"subject_sha256": guest_layer_subject(derived, output)}
    )
    result = write_guest_layer(derived, output, approval, check=lambda: None)
    with tarfile.open(output) as layer:
        files = {item.name: item for item in layer}
        assert files["usr/file"].uid == 0 and files["usr/file"].gid == 42
        assert files["usr/file"].mode == 0o755 and files["usr"].mode == 0o775
        assert files["alias"].issym() and files["alias"].linkname == "/usr/file"
        assert layer.extractfile("usr/file").read() == b"fixture bytes"
    assert (tmp_path / "derived/usr/file").stat().st_uid == os.getuid()
    assert not result["host_chown"] and not result["image_imported"]
    assert not result["guest_runtime_verified"]
    with pytest.raises(ValueError, match="NEW_OWNED_OUTPUT"):
        write_guest_layer(derived, output, approval, check=lambda: None)


def test_layer_uses_separate_exact_scope_before_output(tmp_path):
    from tests.unit.test_arm64_materialization import grant

    from adaptive_agent_harness.porting.arm64_materialization import write_guest_layer

    _, derived = projected(tmp_path)
    run(derived)
    output = tmp_path / "guest-layer.tar"
    with pytest.raises(ValueError, match="APPROVAL"):
        write_guest_layer(derived, output, grant(derived), check=lambda: None)
    assert not output.exists()


def test_guest_layer_change_before_receipt_is_not_accepted(tmp_path):
    from tests.unit.test_arm64_materialization import grant

    from adaptive_agent_harness.porting.arm64_materialization import (
        guest_layer_subject,
        write_guest_layer,
    )

    _, derived = projected(tmp_path)
    run(derived)
    output = tmp_path / "guest-layer.tar"
    approval = grant(derived).model_copy(
        update={"subject_sha256": guest_layer_subject(derived, output)}
    )

    def tamper():
        if output.exists() and output.stat().st_mode & 0o777 == 0o444:
            raw = output.read_bytes()
            output.chmod(0o600)
            output.write_bytes(b"x" + raw[1:])
            output.chmod(0o444)

    with pytest.raises(ValueError, match="OUTPUT_REPLACED"):
        write_guest_layer(derived, output, approval, check=tamper)
    assert output.exists()


def test_full_staging_and_guest_archive_manifest_are_independent_actual_observations(tmp_path):
    from tests.unit.test_arm64_materialization import grant

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.porting.arm64_materialization import (
        guest_layer_subject,
        verify_guest_layer,
        write_guest_layer,
    )

    _, derived = projected(tmp_path)
    result = run(derived)
    assert result["actual_manifest"] == derived["entries"]
    assert result["actual_manifest_sha256"] == content_hash(derived["entries"])
    output = tmp_path / "guest-layer.tar"
    approval = grant(derived).model_copy(
        update={"subject_sha256": guest_layer_subject(derived, output)}
    )
    write_guest_layer(derived, output, approval, check=lambda: None)
    actual = verify_guest_layer(output, derived, check=lambda: None)
    assert actual["actual_manifest"] == derived["guest_entries"]
    assert actual["actual_manifest_sha256"] == content_hash(derived["guest_entries"])
    assert actual["verified"] and not actual["mounted_guest_ownership_verified"]
    changed = deepcopy(derived)
    changed["guest_entries"]["usr/file"]["mode"] = 0o777
    with pytest.raises(ValueError, match="MANIFEST_MISMATCH"):
        verify_guest_layer(output, changed, check=lambda: None)
