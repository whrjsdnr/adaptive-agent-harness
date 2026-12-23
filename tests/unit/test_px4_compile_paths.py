"""Compile-only paths fail before Docker dispatch; old source roots stay fixed."""

import hashlib
import os
import time
from uuid import uuid4

import pytest
from pydantic import ValidationError

from adaptive_agent_harness.contracts.px4_compile import PX4CompilePaths, PX4SourceMount
from adaptive_agent_harness.porting.px4_compile_paths import (
    verify_compile_create,
    verify_compile_paths,
    verify_source_trees,
)


@pytest.fixture
def paths(tmp_path):
    for name in ("original-source", "prepared", "artifacts-new", "execution-new"):
        (tmp_path / name).mkdir()
    return PX4CompilePaths(
        run_id=uuid4(),
        image_id="sha256:" + "a" * 64,
        source_mounts=(
            PX4SourceMount(
                source=tmp_path / "original-source", destination="/opt/aah-input/sources/PX4"
            ),
        ),
        prepared_root=tmp_path / "prepared",
        artifact_root=tmp_path / "artifacts-new",
        execution_root=tmp_path / "execution-new",
        owner_uid=os.getuid(),
    )


def bind(paths):
    (paths.artifact_root / "checkpoint-binding.json").write_text("{}")


def test_source_is_independent_of_new_execution(paths):
    verify_compile_paths(paths, binding_exists=False)
    bind(paths)
    argv = paths.create_argv()
    assert argv[argv.index("--pull") + 1] == "never"
    verify_compile_create(paths, argv)
    assert "original-source" in " ".join(argv)
    assert str(paths.execution_root) not in " ".join(argv)
    assert all(m.render().endswith(",readonly") for m in paths.mounts)
    assert not any(x in argv for x in ("commit", "build", "pull", "apt-get"))


@pytest.mark.parametrize("mutation", ["source", "resource", "writable", "image", "extra"])
def test_rendered_argv_tamper_rejected(paths, mutation):
    bind(paths)
    argv = paths.create_argv()
    if mutation == "source":
        i = next(i for i, v in enumerate(argv) if "original-source" in v)
        argv[i] = argv[i].replace("original-source", "execution-new/missing-source")
    elif mutation == "resource":
        argv[argv.index("--memory") + 1] = "6442450944"
    elif mutation == "writable":
        i = argv.index("--mount") + 1
        argv[i] = argv[i].removesuffix(",readonly")
    elif mutation == "image":
        argv[argv.index(paths.image_id)] = "mutable:tag"
    else:
        argv.append("--privileged")
    with pytest.raises(ValueError, match="ARGV_CHANGED"):
        verify_compile_create(paths, argv)


def test_missing_source_rejected(paths):
    paths.source_mounts[0].source.rmdir()
    with pytest.raises((ValueError, FileNotFoundError)):
        verify_compile_paths(paths, binding_exists=False)


def test_source_symlink_rejected(paths, tmp_path):
    source = paths.source_mounts[0].source
    source.rmdir()
    source.symlink_to(paths.prepared_root, target_is_directory=True)
    with pytest.raises(ValueError):
        verify_compile_paths(paths, binding_exists=False)


def test_existing_binding_blocks_reuse(paths):
    bind(paths)
    with pytest.raises(ValueError, match="ALREADY_EXISTS"):
        verify_compile_paths(paths, binding_exists=False)


def test_wrong_owner_rejected(paths):
    changed = paths.model_copy(update={"owner_uid": os.getuid() + 1})
    with pytest.raises(ValueError, match="IDENTITY_INVALID"):
        verify_compile_paths(changed, binding_exists=False)


def test_overlapping_roots_rejected(paths):
    data = paths.model_dump()
    data["execution_root"] = paths.artifact_root / "nested"
    with pytest.raises(ValidationError, match="OVERLAP"):
        PX4CompilePaths.model_validate(data)


def test_duplicate_mount_rejected(paths):
    data = paths.model_dump()
    data["source_mounts"] *= 2
    with pytest.raises(ValidationError):
        PX4CompilePaths.model_validate(data)


@pytest.mark.parametrize("destination", ["relative", "/opt/../etc", "/x,dst=/etc", "/x\n"])
def test_mount_syntax(destination, tmp_path):
    with pytest.raises(ValidationError):
        PX4SourceMount(source=tmp_path, destination=destination)


def fingerprint(root):
    path = root / "source.c"
    path.write_bytes(b"source")
    return {
        str(root): {
            "files": {
                "source.c": {
                    "kind": "regular",
                    "sha256": hashlib.sha256(b"source").hexdigest(),
                    "mode": path.stat().st_mode & 0o7777,
                }
            }
        }
    }


def test_source_hash_and_additions_detected(paths):
    root = paths.source_mounts[0].source
    record = fingerprint(root)
    verify_source_trees(record, deadline=time.monotonic() + 10, owner_uid=os.getuid())
    (root / "source.c").write_bytes(b"changed")
    with pytest.raises(ValueError, match="TREE_CHANGED"):
        verify_source_trees(record, deadline=time.monotonic() + 10, owner_uid=os.getuid())


def test_source_symlink_escape_detected(paths):
    root = paths.source_mounts[0].source
    record = fingerprint(root)
    (root / "escape").symlink_to(paths.prepared_root)
    with pytest.raises(ValueError, match="SYMLINK_ESCAPE"):
        verify_source_trees(record, deadline=time.monotonic() + 10, owner_uid=os.getuid())


def test_source_budget_exhaustion(paths):
    record = fingerprint(paths.source_mounts[0].source)
    with pytest.raises(TimeoutError):
        verify_source_trees(record, deadline=time.monotonic() - 1, owner_uid=os.getuid())
