"""Filesystem verification for compile-only requests; no Docker dispatch."""

import hashlib
import os
import time
from pathlib import Path

from adaptive_agent_harness.contracts.px4_compile import PX4CompilePaths
from adaptive_agent_harness.harness._utils import no_symlink_ancestors


def verify_compile_paths(paths: PX4CompilePaths, *, binding_exists: bool) -> None:
    for path in (paths.artifact_root, paths.execution_root, paths.prepared_root):
        no_symlink_ancestors(path)
        if not path.is_dir() or path.stat().st_uid != paths.owner_uid:
            raise ValueError("PX4_DIRECTORY_IDENTITY_INVALID:" + str(path))
    for mount in paths.mounts:
        path = mount.source
        no_symlink_ancestors(path)
        if path == paths.artifact_root / "checkpoint-binding.json" and not binding_exists:
            if path.exists():
                raise ValueError("PX4_BINDING_ALREADY_EXISTS")
            continue
        info = path.stat()
        if info.st_uid != paths.owner_uid or not (path.is_dir() or path.is_file()):
            raise ValueError("PX4_MOUNT_IDENTITY_INVALID:" + str(path))
        if path.is_file() and info.st_nlink != 1:
            raise ValueError("PX4_MOUNT_HARDLINK_INVALID")


def verify_compile_create(paths: PX4CompilePaths, argv: list[str]) -> None:
    if argv != paths.create_argv():
        raise ValueError("PX4_COMPILE_ARGV_CHANGED")
    verify_compile_paths(paths, binding_exists=True)


def verify_source_trees(roots: dict, *, deadline: float, owner_uid: int) -> None:
    """Compare complete original trees, including safe internal symlink identities."""
    for name, expected in roots.items():
        root = Path(name)
        no_symlink_ancestors(root)
        if not root.is_dir() or root.stat().st_uid != owner_uid:
            raise ValueError("PX4_SOURCE_ROOT_INVALID:" + name)
        actual = {}
        for path in root.rglob("*"):
            if time.monotonic() >= deadline:
                raise TimeoutError("PX4_SOURCE_VERIFICATION_DEADLINE")
            relative = str(path.relative_to(root))
            if path.lstat().st_uid != owner_uid:
                raise ValueError("PX4_SOURCE_OWNER_CHANGED:" + relative)
            if path.is_symlink():
                if not path.resolve(strict=True).is_relative_to(root):
                    raise ValueError("PX4_SOURCE_SYMLINK_ESCAPE:" + relative)
                actual[relative] = {"kind": "symlink", "target": os.readlink(path)}
            elif path.is_file():
                if path.stat().st_nlink != 1:
                    raise ValueError("PX4_SOURCE_HARDLINK:" + relative)
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                actual[relative] = {
                    "kind": "regular",
                    "sha256": digest,
                    "mode": path.stat().st_mode & 0o7777,
                }
            elif not path.is_dir():
                raise ValueError("PX4_SOURCE_SPECIAL_FILE:" + relative)
        if actual != expected["files"]:
            raise ValueError("PX4_SOURCE_TREE_CHANGED:" + name)
