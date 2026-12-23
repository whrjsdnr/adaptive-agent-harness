"""Approved inert RootFS file placement; no chown, installer, image or guest execution.

The caller owns Session reservation, Audit and protection checks. This module
requires the existing exact INVOKE_TOOL approval and delegates stream acquisition
to an adapter. A materialized build context is not a verified guest filesystem.
"""

import hashlib
import os
import stat
import tarfile
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from pathlib import Path, PurePosixPath

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.integration import IntegrationAction, IntegrationApproval
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.oci_rootfs import image_path
from adaptive_agent_harness.porting.px4_runtime_bundle import resolve_image_file
from adaptive_agent_harness.porting.rootfs_io import operation


def derive_unprivileged_plan(
    original: dict, *, destination: Path, host_uid: int, host_gid: int, implementation_sha256: str
) -> dict:
    """Plan-only exact privilege removal; never change Base or grant execution.

    Staging ownership is the caller's unprivileged UID. Guest ownership remains
    separate metadata for a subsequently approved isolated image assembly.
    """
    validate_materialization_plan(original)
    if type(host_uid) is not int or type(host_gid) is not int or min(host_uid, host_gid) <= 0:
        raise ValueError("ARM64_UNPRIVILEGED_STAGING_OWNER_REQUIRED")
    result = deepcopy(original)
    guest = deepcopy(original["entries"])
    changes = []
    for name, row in guest.items():
        if row["mode"] & 0o6000:
            changes.append(
                {"path": name, "before": deepcopy(row), "after_mode": row["mode"] & ~0o6000}
            )
            row["mode"] &= ~0o6000
    result.update(
        {
            "destination": str(destination),
            "implementation_sha256": implementation_sha256,
            "host_uid": host_uid,
            "host_gid": host_gid,
            "guest_entries": guest,
            "security_projection": {
                "parent_plan_sha256": content_hash(original),
                "source_manifest_sha256": content_hash(original["entries"]),
                "guest_manifest_sha256": content_hash(guest),
                "changes": changes,
                "only_mode_bits_removed": 0o6000,
                "capability_xattrs_copied": False,
                "guest_ownership_attested": False,
                "runtime_effect": "UNKNOWN_NOT_EXECUTED",
            },
            "logical_ownership": "Staging owned by nonroot host; guest ownership metadata requires isolated image attestation",
        }
    )
    result["entries"] = {
        name: {**row, "uid": host_uid, "gid": host_gid} for name, row in guest.items()
    }
    validate_materialization_plan(result)
    return result


def guest_layer_subject(plan: dict, output: Path) -> str:
    return content_hash(
        {
            "operation": "ARM64_INERT_GUEST_LAYER_V1",
            "plan_sha256": content_hash(plan),
            "output": str(output),
        }
    )


class _CheckedLayerSource:
    def __init__(self, body, check):
        self.body, self.check = body, check
        self.digest, self.count = hashlib.sha256(), 0

    def read(self, size):
        self.check()
        raw = self.body.read(size)
        self.digest.update(raw)
        self.count += len(raw)
        return raw


def write_guest_layer(
    plan: dict, output: Path, approval: IntegrationApproval, *, check, diagnostics=None
) -> dict:
    """Inert tar metadata preserves guest IDs without host chown or image import.

    Requires separate exact tool authority. Failed output remains quarantined.
    This is not a mounted RootFS, Docker image or runtime verification.
    """
    validate_materialization_plan(plan)
    if "guest_entries" not in plan:
        raise ValueError("ARM64_GUEST_LAYER_SECURITY_PROJECTION_REQUIRED")
    root = Path(plan["destination"])
    no_symlink_ancestors(output)
    if not output.is_absolute() or output.parent != root.parent or output.exists():
        raise ValueError("ARM64_GUEST_LAYER_NEW_OWNED_OUTPUT_REQUIRED")
    subject = guest_layer_subject(plan, output)
    approval.require(IntegrationAction.TOOL, subject)
    check()
    before = verify_materialized_tree(root, plan, diagnostics=diagnostics)
    if not before["ownership_verified"]:
        raise ValueError("ARM64_GUEST_LAYER_STAGING_OWNER")
    with (
        _parent_fd(output.parent, output.name) as (output_parent, output_leaf),
        os.fdopen(
            os.open(
                output_leaf,
                os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=output_parent,
            ),
            "w+b",
        ) as raw,
    ):
        os.fchmod(raw.fileno(), 0o600)
        with tarfile.open(fileobj=raw, mode="w|", format=tarfile.PAX_FORMAT) as layer:
            for name, row in sorted(plan["guest_entries"].items()):
                check()
                approval.require(IntegrationAction.TOOL, subject)
                info = tarfile.TarInfo(name)
                info.mode, info.uid, info.gid = row["mode"], row["uid"], row["gid"]
                info.mtime = 0
                if row["kind"] == "directory":
                    info.type = tarfile.DIRTYPE
                    layer.addfile(info)
                elif row["kind"] == "symlink":
                    info.type, info.linkname = tarfile.SYMTYPE, row["target"]
                    layer.addfile(info)
                else:
                    info.size = row["size"]
                    with _parent_fd(root, name) as (parent, leaf):
                        with os.fdopen(
                            os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent), "rb"
                        ) as body:

                            def guard():
                                check()
                                approval.require(IntegrationAction.TOOL, subject)

                            guarded = _CheckedLayerSource(body, guard)
                            # Inclusive tar member append, not a raw disk write
                            # or hardware-throughput measurement.
                            with operation(diagnostics, "File Write", "rootfs-layer.tar:" + name):
                                layer.addfile(info, guarded)
                            if (
                                guarded.count != row["size"]
                                or guarded.digest.hexdigest() != row["sha256"]
                            ):
                                raise ValueError("ARM64_GUEST_LAYER_STREAM_CHANGED")
        with operation(diagnostics, "File Flush", "rootfs-layer.tar"):
            raw.flush()
        with operation(diagnostics, "fsync", "rootfs-layer.tar"):
            os.fsync(raw.fileno())
        os.fchmod(raw.fileno(), 0o444)
        raw.seek(0)
        with operation(diagnostics, "SHA-256", "rootfs-layer.tar"):
            digest = hashlib.file_digest(raw, "sha256").hexdigest()
        identity = os.fstat(raw.fileno())
    check()
    verify_materialized_tree(root, plan, diagnostics=diagnostics)
    no_symlink_ancestors(output)
    actual = output.lstat()
    fields = (
        "st_dev",
        "st_ino",
        "st_size",
        "st_nlink",
        "st_mode",
        "st_uid",
        "st_gid",
        "st_mtime_ns",
        "st_ctime_ns",
    )
    if actual.st_nlink != 1 or any(getattr(actual, k) != getattr(identity, k) for k in fields):
        raise ValueError("ARM64_GUEST_LAYER_OUTPUT_REPLACED")
    return {
        "path": str(output),
        "sha256": digest,
        "bytes": identity.st_size,
        "guest_manifest_sha256": content_hash(plan["guest_entries"]),
        "host_chown": False,
        "image_imported": False,
        "guest_runtime_verified": False,
    }


@contextmanager
def _parent_fd(root: Path, name: str, identity=None):
    """Walk with openat/NOFOLLOW so a swapped parent cannot redirect a write."""
    with ExitStack() as stack:
        current = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, current)
        actual = os.fstat(current)
        if identity is not None and (actual.st_dev, actual.st_ino) != identity:
            raise ValueError("ARM64_ROOTFS_ROOT_REPLACED")
        parts = PurePosixPath(name).parts
        for part in parts[:-1]:
            current = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            stack.callback(os.close, current)
        yield current, parts[-1]


def validate_materialization_plan(plan: dict, *, check=lambda: None) -> None:
    check()
    entries, sources = plan["entries"], plan["sources"]
    if "security_projection" in plan:
        projection, guest = plan["security_projection"], plan["guest_entries"]
        if (
            content_hash(guest) != projection["guest_manifest_sha256"]
            or set(entries) != set(guest)
            or projection["only_mode_bits_removed"] != 0o6000
            or projection["capability_xattrs_copied"] is not False
            or any(type(plan[k]) is not int or plan[k] <= 0 for k in ("host_uid", "host_gid"))
        ):
            raise ValueError("ARM64_ROOTFS_SECURITY_PROJECTION")
        for name, row in entries.items():
            check()
            if row != {**guest[name], "uid": plan["host_uid"], "gid": plan["host_gid"]}:
                raise ValueError("ARM64_ROOTFS_STAGING_PROJECTION")
        changed = set()
        restored = deepcopy(guest)
        for item in projection["changes"]:
            check()
            name, before = item["path"], item["before"]
            if (
                name in changed
                or not before["mode"] & 0o6000
                or item["after_mode"] != before["mode"] & ~0o6000
                or guest[name] != {**before, "mode": item["after_mode"]}
            ):
                raise ValueError("ARM64_ROOTFS_PRIVILEGE_PROJECTION")
            restored[name] = before
            changed.add(name)
        if content_hash(restored) != projection["source_manifest_sha256"] or any(
            r["mode"] & 0o6000 for r in guest.values()
        ):
            raise ValueError("ARM64_ROOTFS_SOURCE_PERMISSION_MANIFEST")
    regular = {p for p, row in entries.items() if row["kind"] == "regular"}
    if regular != set(sources):
        raise ValueError("ARM64_ROOTFS_SOURCE_SET")
    for path, row in entries.items():
        check()
        pure = PurePosixPath(path)
        if (
            not path
            or path == "."
            or pure.is_absolute()
            or str(pure) != path
            or ".." in pure.parts
            or "\\" in path
            or "\x00" in path
            or any(p.startswith(".wh.") for p in pure.parts)
        ):
            raise ValueError("ARM64_ROOTFS_PLAN_PATH")
        if row["kind"] not in {"directory", "regular", "symlink"}:
            raise ValueError("ARM64_ROOTFS_SPECIAL_OR_HARDLINK")
        if (
            any(type(row.get(k)) is not int or row[k] < 0 for k in ("mode", "uid", "gid"))
            or row["mode"] > 0o7777
        ):
            raise ValueError("ARM64_ROOTFS_MODE_OR_OWNER")
        for parent in pure.parents:
            if str(parent) != "." and entries.get(str(parent), {}).get("kind") != "directory":
                raise ValueError("ARM64_ROOTFS_PARENT_ALIAS_OR_MISSING")
        if row["kind"] == "regular":
            if row["sha256"] != sources[path]["sha256"] or row["size"] != sources[path]["bytes"]:
                raise ValueError("ARM64_ROOTFS_SOURCE_IDENTITY")
            if row["size"] < 0 or row["size"] > plan["maximum_file_bytes"]:
                raise ValueError("ARM64_ROOTFS_FILE_LIMIT")
        if row["kind"] == "symlink":
            target = row["target"]
            if not target or "\x00" in target or "\\" in target:
                raise ValueError("ARM64_ROOTFS_LINK_TARGET")
            # Absolute links are guest-rooted data. Never resolve them on the host.
            parts = [] if target.startswith("/") else list(pure.parent.parts)
            for item in PurePosixPath(target.lstrip("/")).parts:
                if item == "..":
                    if not parts:
                        raise ValueError("ARM64_ROOTFS_LINK_ESCAPE")
                    parts.pop()
                elif item != ".":
                    parts.append(item)
            try:
                resolve_image_file(entries, "/" + path)
            except ValueError as error:
                # Preserve the pinned Base's directory and dangling links as data.
                # Cycles and indirect escapes are never accepted.
                if str(error) not in {"PX4_IMAGE_REGULAR_FILE_REQUIRED"} and not str(
                    error
                ).startswith("PX4_IMAGE_FILE_MISSING:"):
                    raise ValueError("ARM64_ROOTFS_LINK_RESOLUTION") from error
    if sum(entries[p]["size"] for p in regular) > plan["maximum_total_bytes"]:
        raise ValueError("ARM64_ROOTFS_TOTAL_LIMIT")
    check()


def verify_materialized_tree(
    root: Path, plan: dict, *, include_manifest=False, diagnostics=None
) -> dict:
    """Compare every path/byte/mode/link; report host vs logical ownership honestly."""
    no_symlink_ancestors(root)
    expected = plan["entries"]
    actual = {}
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(directory) / name
            actual[path.relative_to(root).as_posix()] = path
    if set(actual) != set(expected):
        raise ValueError("ARM64_ROOTFS_ACTUAL_PATH_SET")
    ownership_differences = []
    manifest = {}
    for name, row in expected.items():
        path = actual[name]
        before = path.lstat()
        kind = (
            "symlink"
            if stat.S_ISLNK(before.st_mode)
            else "directory"
            if stat.S_ISDIR(before.st_mode)
            else "regular"
            if stat.S_ISREG(before.st_mode)
            else "special"
        )
        if kind != row["kind"] or stat.S_IMODE(before.st_mode) != row["mode"]:
            raise ValueError("ARM64_ROOTFS_ACTUAL_KIND_OR_MODE:" + name)
        if "security.capability" in os.listxattr(path, follow_symlinks=False):
            raise ValueError("ARM64_ROOTFS_FILE_CAPABILITY:" + name)
        if (before.st_uid, before.st_gid) != (row["uid"], row["gid"]):
            ownership_differences.append(
                {
                    "path": name,
                    "actual_uid": before.st_uid,
                    "actual_gid": before.st_gid,
                    "logical_uid": row["uid"],
                    "logical_gid": row["gid"],
                }
            )
        if kind == "symlink":
            if os.readlink(path) != row["target"]:
                raise ValueError("ARM64_ROOTFS_ACTUAL_LINK_TARGET")
        elif kind == "regular":
            if before.st_nlink != 1 or before.st_size != row["size"]:
                raise ValueError("ARM64_ROOTFS_ACTUAL_SIZE_OR_HARDLINK")
            with (
                _parent_fd(root, name) as (parent, leaf),
                os.fdopen(
                    os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent), "rb"
                ) as stream,
            ):
                opened = os.fstat(stream.fileno())
                if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                    raise ValueError("ARM64_ROOTFS_ACTUAL_FILE_REPLACED")
                with operation(diagnostics, "SHA-256", name):
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
            after = path.lstat()
            fields = ("st_ino", "st_dev", "st_size", "st_mtime_ns", "st_ctime_ns", "st_nlink")
            if digest != row["sha256"] or any(
                getattr(before, k) != getattr(after, k) for k in fields
            ):
                raise ValueError("ARM64_ROOTFS_ACTUAL_SHA_OR_RACE")
        observed = {
            "kind": kind,
            "mode": stat.S_IMODE(before.st_mode),
            "uid": before.st_uid,
            "gid": before.st_gid,
        }
        if kind == "regular":
            observed.update(size=before.st_size, sha256=digest)
        elif kind == "symlink":
            observed["target"] = os.readlink(path)
        with operation(diagnostics, "Manifest Update", name):
            manifest[name] = observed
    result = {
        "verified_content_modes_links": True,
        "paths": len(actual),
        "ownership_verified": not ownership_differences,
        "ownership_differences": ownership_differences,
        "guest_runtime_verified": False,
        "guest_ownership_verified": False if "guest_entries" in plan else not ownership_differences,
        "file_capabilities_present": False,
        "actual_manifest_sha256": content_hash(manifest),
    }
    if include_manifest:
        result["actual_manifest"] = manifest
    return result


def materialize_rootfs(
    plan: dict,
    approval: IntegrationApproval,
    *,
    read_archive,
    check,
    inspect_content,
    diagnostics=None,
) -> dict:
    """Write a fresh owned build context after caller reservation, never run code.

    read_archive(path, selected_members) yields (member, stream). Archives must be
    SHA-bound by that adapter. inspect_content(path,row) must enforce the exact
    content reviews before opening streams. check() observes caller time/resources.
    Failed output is preserved and never silently removed or retried.
    """
    validate_materialization_plan(plan)
    subject = content_hash(plan)
    approval.require(IntegrationAction.TOOL, subject)
    check()
    if any(row["mode"] & 0o6000 for row in plan["entries"].values()):
        raise ValueError("ARM64_ROOTFS_PRIVILEGED_BITS_REQUIRE_ISOLATED_IMAGE_ASSEMBLY")
    root = Path(plan["destination"])
    if "host_uid" in plan and (os.geteuid(), os.getegid()) != (plan["host_uid"], plan["host_gid"]):
        raise ValueError("ARM64_ROOTFS_HOST_OWNER_CHANGED")
    no_symlink_ancestors(root)
    if not root.is_absolute() or root.exists():
        raise ValueError("ARM64_ROOTFS_NEW_ABSOLUTE_DESTINATION_REQUIRED")
    groups = defaultdict(lambda: defaultdict(list))
    for target, row in plan["sources"].items():
        inspect_content(target, row)
        groups[row["archive"]][row["member"]].append(target)
    root.mkdir(mode=0o700)  # Parent belongs to the enclosing approved session.
    root_stat = root.stat()
    identity = (root_stat.st_dev, root_stat.st_ino)
    for name, row in sorted(
        plan["entries"].items(), key=lambda pair: len(PurePosixPath(pair[0]).parts)
    ):
        if row["kind"] == "directory":
            check()
            with _parent_fd(root, name, identity) as (parent, leaf):
                os.mkdir(leaf, mode=0o700, dir_fd=parent)
    for archive, selected in groups.items():
        seen = set()
        for member, source in read_archive(archive, set(selected)):
            check()
            approval.require(IntegrationAction.TOOL, subject)
            if member not in selected or member in seen:
                raise ValueError("ARM64_ROOTFS_ARCHIVE_MEMBER_SET")
            seen.add(member)
            targets = selected[member]
            with ExitStack() as stack:
                outputs = []
                for target in targets:
                    parent, leaf = stack.enter_context(_parent_fd(root, target, identity))
                    fd = os.open(
                        leaf,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=parent,
                    )
                    outputs.append(stack.enter_context(os.fdopen(fd, "wb")))
                count, digest = 0, hashlib.sha256()
                while chunk := source.read(1024**2):
                    check()
                    approval.require(IntegrationAction.TOOL, subject)
                    count += len(chunk)
                    if any(count > plan["entries"][p]["size"] for p in targets):
                        raise ValueError("ARM64_ROOTFS_STREAM_LIMIT")
                    with operation(diagnostics, "SHA-256", member):
                        digest.update(chunk)
                    for output in outputs:
                        with operation(diagnostics, "File Write", member):
                            output.write(chunk)
                for target, output in zip(targets, outputs, strict=True):
                    expected = plan["entries"][target]
                    if count != expected["size"] or digest.hexdigest() != expected["sha256"]:
                        raise ValueError("ARM64_ROOTFS_STREAM_SHA_OR_SIZE")
                    with operation(diagnostics, "File Flush", target):
                        output.flush()
                    with operation(diagnostics, "fsync", target):
                        os.fsync(output.fileno())
                    os.fchmod(output.fileno(), expected["mode"])
        if seen != set(selected):
            raise ValueError("ARM64_ROOTFS_ARCHIVE_MEMBER_MISSING")
    # Creating links last prevents approved guest aliases redirecting host writes.
    for name, row in plan["entries"].items():
        if row["kind"] == "symlink":
            check()
            with _parent_fd(root, name, identity) as (parent, leaf):
                os.symlink(row["target"], leaf, dir_fd=parent)
    for name, row in sorted(
        plan["entries"].items(), key=lambda pair: -len(PurePosixPath(pair[0]).parts)
    ):
        if row["kind"] == "directory":
            with _parent_fd(root, name, identity) as (parent, leaf):
                fd = os.open(leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                try:
                    os.fchmod(fd, row["mode"])
                    with operation(diagnostics, "Directory Sync", name):
                        os.fsync(fd)
                finally:
                    os.close(fd)
    check()
    if (root.stat().st_dev, root.stat().st_ino) != identity:
        raise ValueError("ARM64_ROOTFS_ROOT_REPLACED")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with operation(diagnostics, "Directory Sync", "."):
            os.fsync(fd)
    finally:
        os.close(fd)
    return verify_materialized_tree(
        root, plan, include_manifest="guest_entries" in plan, diagnostics=diagnostics
    )


def verify_guest_layer(path: Path, plan: dict, *, check) -> dict:
    """Read all inert tar bytes/headers; no extraction or loader execution."""
    expected, actual, total = plan["guest_entries"], {}, 0
    with tarfile.open(path, mode="r|") as archive:
        for item in archive:
            check()
            name = image_path(item.name)
            if name not in expected or name in actual:
                raise ValueError("ARM64_LAYER_PATH_SET")
            row = {
                "kind": "directory"
                if item.isdir()
                else "regular"
                if item.isfile()
                else "symlink"
                if item.issym()
                else "special",
                "mode": item.mode,
                "uid": item.uid,
                "gid": item.gid,
            }
            if item.pax_headers and any("xattr" in key.lower() for key in item.pax_headers):
                raise ValueError("ARM64_LAYER_XATTR")
            if item.isfile():
                total += item.size
                if total > plan["maximum_total_bytes"] or item.size != expected[name].get("size"):
                    raise ValueError("ARM64_LAYER_SIZE_LIMIT")
                with archive.extractfile(item) as body:
                    digest = hashlib.sha256()
                    while chunk := body.read(1024**2):
                        check()
                        digest.update(chunk)
                row.update(size=item.size, sha256=digest.hexdigest())
            elif item.issym():
                row["target"] = item.linkname
            if row != expected[name]:
                raise ValueError("ARM64_LAYER_MANIFEST_MISMATCH:" + name)
            actual[name] = row
    if set(actual) != set(expected):
        raise ValueError("ARM64_LAYER_PATH_SET")
    return {
        "actual_manifest": actual,
        "actual_manifest_sha256": content_hash(actual),
        "paths": len(actual),
        "verified": True,
        "mounted_guest_ownership_verified": False,
    }
