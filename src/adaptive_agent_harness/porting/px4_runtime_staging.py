"""Portable, data-only source staging guards shared by host and build guest.

This module deliberately uses only the standard library. The reviewed guest
receives the exact same bytes; no basename inference or Docker dispatch occurs.
"""

import hashlib
import json
import os
import stat
from datetime import datetime
from pathlib import Path, PurePosixPath


def inventory_hash(files: dict) -> str:
    return hashlib.sha256(
        json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _absolute(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (
        not path.is_absolute()
        or str(path) != value
        or ".." in path.parts
        or value.startswith("//")
        or any(c in value for c in "\n\r,\x00")
    ):
        raise ValueError("STAGING_PATH_NOT_CANONICAL")
    return path


def validate_staging_plan(plan: dict, roots: dict, mounts: dict[str, str]) -> None:
    """Bind host roots, readonly guest mounts and copy/verification destinations."""
    if (
        set(plan) != {"version", "artifact_root", "execution_root", "sources"}
        or plan["version"] != 1
        or type(plan["version"]) is not int
    ):
        raise ValueError("STAGING_PLAN_SCHEMA")
    outputs = [_absolute(plan[n]) for n in ("artifact_root", "execution_root")]
    seen_sources, seen_names = set(), set()
    for row in plan["sources"]:
        if set(row) != {
            "source_root",
            "input_root",
            "staged_source_root",
            "file_count",
            "inventory_sha256",
        }:
            raise ValueError("STAGING_SOURCE_SCHEMA")
        source = _absolute(row["source_root"])
        guest = _absolute(row["input_root"])
        staged = _absolute(row["staged_source_root"])
        if (
            row["source_root"] in seen_sources
            or guest.name in seen_names
            or guest.parent != PurePosixPath("/opt/aah-input/sources")
            or staged != PurePosixPath("/opt/aah-build/sources") / guest.name
            or mounts.get(str(source)) != str(guest)
            or str(source) not in roots
        ):
            raise ValueError("STAGING_MAPPING_MISMATCH:" + str(source))
        files = roots[str(source)]["files"]
        if (
            type(row["file_count"]) is not int
            or row["file_count"] != len(files)
            or row["inventory_sha256"] != inventory_hash(files)
        ):
            raise ValueError("STAGING_MANIFEST_MISMATCH:" + str(source))
        for name in files:
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or str(path) != name or name == ".":
                raise ValueError("STAGING_MANIFEST_PATH_ESCAPE")
        seen_sources.add(str(source))
        seen_names.add(guest.name)
        outputs.append(source)
    if seen_sources != set(roots) or seen_sources != set(mounts):
        raise ValueError("STAGING_SOURCE_SET_MISMATCH")
    for i, left in enumerate(outputs):
        for right in outputs[i + 1 :]:
            if left == right or left in right.parents or right in left.parents:
                raise ValueError("STAGING_ROOT_OVERLAP")


def make_staging_plan(
    *, roots: dict, mounts: dict[str, str], artifact: str, execution: str
) -> dict:
    plan = {
        "version": 1,
        "artifact_root": artifact,
        "execution_root": execution,
        "sources": [
            {
                "source_root": source,
                "input_root": guest,
                "staged_source_root": "/opt/aah-build/sources/" + PurePosixPath(guest).name,
                "file_count": len(roots[source]["files"]),
                "inventory_sha256": inventory_hash(roots[source]["files"]),
            }
            for source, guest in mounts.items()
        ],
    }
    validate_staging_plan(plan, roots, mounts)
    return plan


def validate_staging_outputs(plan: dict, *, owner_uid: int) -> None:
    """Reject duplicate runs before Docker creation; mkdir remains exclusive later."""
    for key in ("artifact_root", "execution_root"):
        path = Path(str(_absolute(plan[key])))
        for ancestor in (path, *path.parents):
            if ancestor.is_symlink():
                raise ValueError("STAGING_OUTPUT_SYMLINK")
        if path.exists() or not path.parent.is_dir() or path.parent.stat().st_uid != owner_uid:
            raise ValueError("STAGING_OUTPUT_EXISTS_OR_PARENT_INVALID")


def _identity(info: os.stat_result) -> tuple:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_uid,
        info.st_gid,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def inspect_staged_tree(root: Path) -> dict[str, dict]:
    """Reject escapes, hardlinks, replacement races and changed permissions/bytes."""
    for ancestor in (root, *root.parents):
        if ancestor.is_symlink():
            raise ValueError("STAGING_SYMLINK_ANCESTOR")
    if not root.is_dir():
        raise ValueError("STAGING_ROOT_MISSING:" + str(root))
    directories = [(root, _identity(root.stat()))]
    files = {}
    for directory, dirs, names in os.walk(root, followlinks=False):
        for name in (*dirs, *names):
            path = Path(directory) / name
            before = path.lstat()
            relative = path.relative_to(root).as_posix()
            if stat.S_ISLNK(before.st_mode):
                try:
                    target = path.resolve(strict=True)
                except (OSError, RuntimeError) as error:
                    raise ValueError("STAGING_LINK_INVALID:" + relative) from error
                if not target.is_relative_to(root):
                    raise ValueError("STAGING_LINK_ESCAPE:" + relative)
                files[relative] = {"kind": "symlink", "target": os.readlink(path)}
            elif stat.S_ISREG(before.st_mode):
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    if before.st_nlink != 1 or _identity(before) != _identity(
                        os.fstat(stream.fileno())
                    ):
                        raise ValueError("STAGING_FILE_IDENTITY:" + relative)
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    if _identity(before) != _identity(os.fstat(stream.fileno())):
                        raise ValueError("STAGING_FILE_CHANGED:" + relative)
                files[relative] = {
                    "kind": "regular",
                    "sha256": digest,
                    "mode": stat.S_IMODE(before.st_mode),
                }
            elif stat.S_ISDIR(before.st_mode):
                directories.append((path, _identity(before)))
            else:
                raise ValueError("STAGING_SPECIAL_FILE:" + relative)
            if _identity(before) != _identity(path.lstat()):
                raise ValueError("STAGING_FILE_CHANGED:" + relative)
    if any(_identity(path.stat()) != identity for path, identity in directories):
        raise ValueError("STAGING_DIRECTORY_CHANGED")
    return files


def verify_staged_source(row: dict, expected: dict) -> dict:
    actual = inspect_staged_tree(Path(row["staged_source_root"]))
    if (
        actual != expected
        or len(actual) != row["file_count"]
        or inventory_hash(actual) != row["inventory_sha256"]
    ):
        raise ValueError("STAGED_SOURCE_CHANGED:" + row["staged_source_root"])
    return {
        "root": row["staged_source_root"],
        "files": len(actual),
        "sha256": inventory_hash(actual),
    }


def validate_preserved_container(inspect: dict, checkpoint: dict, *, now: datetime) -> None:
    """Read-only eligibility, never an authorization to restart or remove."""
    expiry = datetime.fromisoformat(checkpoint["expires_at"])
    state = inspect["State"]
    if now >= expiry:
        raise ValueError("PRESERVED_CONTAINER_EXPIRED")
    if (
        checkpoint["status"] != "STOPPED_NOT_AN_IMAGE"
        or inspect["Id"] != checkpoint["container_id"]
        or inspect["Config"]["Labels"].get("org.adaptive-harness.phase13-build")
        != checkpoint["run_id"]
        or state.get("Status") != "exited"
        or state.get("Running") is not False
        or state.get("Pid") != 0
    ):
        raise ValueError("PRESERVED_CONTAINER_IDENTITY_OR_STATE")
