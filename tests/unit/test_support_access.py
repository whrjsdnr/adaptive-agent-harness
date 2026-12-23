"""Pre-create DAC/metadata checks require no actual container or UID switching."""

import hashlib

import pytest

from adaptive_agent_harness.porting.support_access import (
    inspect_support_access,
    permits,
    prepare_support_copy,
)


def check(root, files, **changes):
    args = dict(
        uid=65532,
        gid=65532,
        mount_target="/opt/harness",
        readonly=True,
        read_only_rootfs=True,
        guest_ancestors={"/": True, "/opt": True},
    )
    args.update(changes)
    return inspect_support_access(root, files, **args)


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "private" / "support"
    root.parent.mkdir(mode=0o700)
    prepare_support_copy(root, {"simulation_supervisor.py": b"pass", "gz": b"fixture executable"})
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()}
    yield root, hashes
    # Allow pytest cleanup of this fixture's sealed directory only.
    root.chmod(0o700)


def test_0700_is_blocked_for_nonowner_before_create(tree):
    root, files = tree
    root.chmod(0o700)
    with pytest.raises(ValueError, match="DAC_DENIED"):
        check(root, files)


def test_0755_0555_access_and_private_host_parent_are_distinct_namespaces(tree):
    root, files = tree
    for mode in (0o755, 0o555):
        root.chmod(mode)
        result = check(root, files)
        assert result["metadata"]["."]["mode"] == mode
    assert root.parent.stat().st_mode & 0o777 == 0o700


def test_unreadable_file_or_nonexecutable_helper_blocked(tree):
    root, files = tree
    for name, mode in [("simulation_supervisor.py", 0o400), ("gz", 0o444)]:
        f = root / name
        before = f.stat().st_mode & 0o777
        f.chmod(mode)
        with pytest.raises(ValueError, match="DAC_DENIED"):
            check(root, files)
        f.chmod(before)


def test_guest_ancestor_traverse_unknown_or_denied_is_blocked(tree):
    root, files = tree
    for ancestors in ({"/": True, "/opt": False}, {"/": True}, {}):
        with pytest.raises(ValueError, match="ANCESTOR_TRAVERSE"):
            check(root, files, guest_ancestors=ancestors)


@pytest.mark.parametrize(
    "changed", [{"mount_target": "/other"}, {"readonly": False}, {"read_only_rootfs": False}]
)
def test_mount_and_rootfs_contract(tree, changed):
    with pytest.raises(ValueError, match="MOUNT_CONTRACT"):
        check(*tree, **changed)


def test_symlink_and_replaced_or_tampered_file_are_rejected(tree, tmp_path):
    root, files = tree
    root.chmod(0o755)
    f = root / "simulation_supervisor.py"
    f.unlink()
    f.symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError):
        check(root, files)
    f.unlink()
    f.write_bytes(b"changed")
    f.chmod(0o444)
    with pytest.raises(ValueError, match="HASH_CHANGED"):
        check(root, files)


def test_same_bytes_replacement_changes_bound_inode_metadata(tree):
    root, files = tree
    before = check(root, files)
    root.chmod(0o755)
    f = root / "simulation_supervisor.py"
    new = root / "replacement"
    new.write_bytes(f.read_bytes())
    new.chmod(0o444)
    new.replace(f)
    root.chmod(0o555)
    after = check(root, files)
    assert (
        before["metadata"]["simulation_supervisor.py"]["inode"]
        != after["metadata"]["simulation_supervisor.py"]["inode"]
    )


def test_uid_gid_selection_is_not_root_or_owner_bypass():
    assert permits(0o700, 123, 456, 123, 456, 1)
    assert not permits(0o700, 123, 456, 65532, 65532, 1)
    assert not permits(0o700, 123, 456, 0, 0, 1)
    assert not permits(0o040, 123, 456, 123, 456, 4)  # Owner class wins, even if group can read.
    assert permits(0o040, 123, 456, 65532, 456, 4)


def test_copy_is_fresh_only_and_preserves_source_modes(tree):
    root, files = tree
    before = root.stat()
    with pytest.raises(FileExistsError):
        prepare_support_copy(root, {"a": b"a"})
    assert root.stat().st_uid == before.st_uid and check(root, files)


def test_scope_metadata_change_and_same_image_uid_proof_are_rechecked(tree, tmp_path):
    import json
    from types import SimpleNamespace as N

    from adaptive_agent_harness.contracts.base import content_hash
    from adaptive_agent_harness.porting.support_access import verify_scope_support_access

    root, files = tree
    proof = {
        "status": "LIVE_VALIDATED",
        "first_failure": None,
        "cleanup_failure": None,
        "container_state": {
            "Image": "sha256:fixture",
            "Config": {"User": "65532:65532", "WorkingDir": "/work"},
        },
    }
    receipt = tmp_path / "receipt.json"
    receipt.write_text(json.dumps(proof))
    digest = hashlib.sha256(receipt.read_bytes()).hexdigest()
    metadata = check(root, files)
    metadata["ancestor_receipt_sha256"] = digest
    scope = N(
        support_root=str(root),
        support_sha256=files,
        support_access_sha256=content_hash(metadata),
        support_ancestor_receipt_path=str(receipt),
        support_ancestor_receipt_sha256=digest,
        profile=N(local_runtime=N(image_id="sha256:fixture")),
        specification=N(
            security=N(user_id=65532, group_id=65532, read_only_rootfs_compatible=N(value=True))
        ),
    )
    assert verify_scope_support_access(scope) == metadata
    root.chmod(0o755)
    with pytest.raises(ValueError, match="METADATA_CHANGED"):
        verify_scope_support_access(scope)
    root.chmod(0o555)
    scope.specification.security.user_id = 65531
    with pytest.raises(ValueError, match="ANCESTOR_PROOF_INVALID"):
        verify_scope_support_access(scope)
    scope.specification.security.user_id = 65532
    receipt.write_text("{}")
    with pytest.raises(ValueError, match="PROOF_CHANGED"):
        verify_scope_support_access(scope)


def test_blocked_access_short_circuits_create_before_docker_dispatch(tree, monkeypatch):
    from types import SimpleNamespace as N

    import adaptive_agent_harness.runtime.px4_simulation as runtime
    from adaptive_agent_harness.runtime.px4_simulation import PX4SimulationDockerCLI

    root, files = tree
    root.chmod(0o700)
    cli = object.__new__(PX4SimulationDockerCLI)
    cli.name = "owned"
    cli.scope = N(profile=N(local_runtime=N(image_id="fixed")), specification="spec")
    monkeypatch.setattr(runtime, "px4_environment", lambda _: {})
    monkeypatch.setattr(runtime, "verify_support", lambda _: check(root, files))
    monkeypatch.setattr(
        runtime.DockerCLI,
        "create_arguments",
        lambda *a, **k: pytest.fail("Docker dispatch reached"),
    )
    with pytest.raises(ValueError, match="DAC_DENIED"):
        cli.create_arguments("owned", "fixed", "spec", {})
