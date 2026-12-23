"""Separate exact OpenCV/Pillow archive RPATH reviews; no runtime authority."""

import hashlib
import os
import posixpath
import re
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.oci_rootfs import (
    FileInspection,
    elf_dynamic_fields,
)
from adaptive_agent_harness.porting.px4_runtime_bundle import parse_runtime_dynamic

WHEEL_SHA = "040575b69e4f3aa761676bace4e3d1b8485fbfaf77ef77b266ab6bda5a3b5e9b"
ENVIRONMENT = "ARM64_OPENCV_ARCHIVE_STATIC_ONLY_V1"
VIRTUAL_ROOT = "/__aah_static__/opencv/" + WHEEL_SHA
PINNED_ELFS = {
    "libxkbcommon-x11-b76c7d31.so.0.0.0": "5f1468cd5ae9076b3820ba2c62ea0ecb0f8e1cc2c3ef37a8574cafacbb8ccb8b",
    "libQt5Gui-b44624ac.so.5.15.13": "fd92629e44817a3619c5b66fa2a22a41c9424c958dc43d6fe536bf7cf35bb5f3",
    "libQt5XcbQpa-6e8349c2.so.5.15.13": "ed266a6ae04e96d6db7d242f9f7203a25510dde10068dac691634d03b593248a",
    "libQt5Test-61fb7151.so.5.15.13": "167f9022c0ac7d70f8561acc31d3541a6ee9bc669b4756752c837d8e5013d49f",
    "libQt5Widgets-707c612e.so.5.15.13": "464a8204626128932fb7db269aa5dc1467e297e0d49f675600de3da2b41ddf8f",
}
PILLOW_WHEEL_SHA = "d9c7f76c0673154f044e9d78c8655fb4213f6ca31a836df48b40fe5d187717b9"
PILLOW_ENVIRONMENT = "ARM64_PILLOW_ARCHIVE_STATIC_ONLY_V1"
PILLOW_PINNED_ELFS = {
    "libbrotlidec-53ab751a.so.1.2.0": "209889d4e37718e8c2dc21d446a0ae8b7c21bd44ef5dd88a22854c81e912b4f6",
    "libfreetype-c6d69da6.so.6.20.6": "f6f00e7b1e0219e3562f6bbc85184a5237e59b7ee9acd731ed3a5d9f9cfbd301",
    "libharfbuzz-905f7917.so.0.61421.0": "82dac4dd891dce97aa695d920ae66da99af7a3ee5559197f49484292bd47aca8",
    "libtiff-fb36a6b9.so.6.2.0": "73d459525e34ce575e0ab576672feb5f67c67a9780fad642adc3ab63b39d3ca5",
    "libwebp-bac0fc6b.so.7.2.0": "2e20402cfbe7a8acc8dc2bc4b8a35f76c8fb62c84604b2ecb20ce13410512e3e",
    "libwebpdemux-b0a60f8c.so.2.0.17": "dcce264eb0bf39314bad39a92840acfed22fb968262486a383b86b1e380b1832",
    "libwebpmux-fec2c160.so.3.1.2": "59d54ac689699db0a859c62e2b6e8a2b5672df8f67c38030a52f66a0b4fd8116",
    "libxcb-d77ff8de.so.1.1.0": "451478f6c0feb09e1637bde9e5f670f342b5299e68c2f8848f6cf3ae964c431d",
}

# A separate system-DEB policy: neither Wheel exception authorizes this file.
LLVM_DEB_SHA = "8a48e1a49f7fcc3be74e697767d72902f4b03041401d1529bcfad1849df39148"
LLVM_ELF_SHA = "deedb2db087ef76313adb278f2f720ee8ddd163ec0ba2e06ab4f69227534664f"
LLVM_MEMBER = "usr/lib/aarch64-linux-gnu/libLLVM.so.19.1"
LLVM_ENVIRONMENT = "ARM64_LLVM_SIGNED_BASE_DEB_VIRTUAL_STATIC_ONLY_V1"


def llvm_runpath_subject(
    artifact_sha: str, member: str, digest: str, dynamic: dict, entries: dict
) -> dict:
    """Bind a proposed static exception to immutable virtual bytes, never a Mount.

    The absent search directory must stay absent. Its parent is not silently
    substituted for it; Loader execution and future writable overlays stay out
    of scope. Callers still require an external exact-review approval.
    """
    if (artifact_sha, member, digest) != (LLVM_DEB_SHA, LLVM_MEMBER, LLVM_ELF_SHA):
        raise ValueError("LLVM_RUNPATH_ARTIFACT_SCOPE")
    if (
        dynamic.get("machine") != 183
        or dynamic.get("status") != "STATIC_PARSED"
        or dynamic.get("rpath") != []
        or dynamic.get("runpath") != ["$ORIGIN/../lib"]
        or dynamic.get("soname") != "libLLVM.so.19.1"
    ):
        raise ValueError("LLVM_RUNPATH_DYNAMIC_SCOPE")
    expected_needed = {
        "libffi.so.8",
        "libedit.so.2",
        "libm.so.6",
        "libz3.so.4",
        "libz.so.1",
        "libzstd.so.1",
        "libxml2.so.2",
        "libstdc++.so.6",
        "libgcc_s.so.1",
        "libc.so.6",
        "ld-linux-aarch64.so.1",
    }
    if set(dynamic.get("needed", [])) != expected_needed or len(dynamic["needed"]) != 11:
        raise ValueError("LLVM_RUNPATH_NEEDED_SCOPE")
    entry = entries.get(member, {})
    if entry.get("kind") != "regular" or entry.get("sha256") != digest:
        raise ValueError("LLVM_RUNPATH_FILE_SCOPE")
    resolved = posixpath.normpath(posixpath.dirname(member) + "/../lib")
    if resolved != "usr/lib/lib" or resolved in entries:
        raise ValueError("LLVM_RUNPATH_ABSENT_DIRECTORY_REQUIRED")
    checked = []
    for name in ("usr", "usr/lib", "usr/lib/aarch64-linux-gnu", member):
        e = entries.get(name, {})
        if (
            e.get("kind") != ("regular" if name == member else "directory")
            or e.get("uid") != 0
            or e.get("gid") != 0
            or e.get("mode", 0o7777) & 0o7022
            or not e.get("mode", 0) & 0o400
            or (name != member and not e.get("mode", 0) & 0o100)
        ):
            raise ValueError("LLVM_RUNPATH_LINK_OR_WRITABLE_PARENT")
        checked.append({"path": name, **e})
    # Only the signed package's one direct same-directory alias is in scope.
    aliases = []
    for name, e in entries.items():
        if e.get("kind") in {"symlink", "hardlink"}:
            target = e.get("target", "")
            absolute = (
                target.lstrip("/")
                if target.startswith("/")
                else (
                    target
                    if e["kind"] == "hardlink"
                    else posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
                )
            )
            if absolute == member:
                if (
                    name != "usr/lib/aarch64-linux-gnu/libLLVM-19.so"
                    or e["kind"] != "symlink"
                    or target != "libLLVM.so.19.1"
                    or e.get("uid") != 0
                    or e.get("gid") != 0
                ):
                    raise ValueError("LLVM_RUNPATH_FILE_ALIAS")
                aliases.append({"path": name, **e})
    providers = []
    for needed in dynamic["needed"]:
        candidates = [
            {"path": name, "sha256": e["sha256"]}
            for name, e in entries.items()
            if e.get("kind") == "regular"
            and e.get("elf", {}).get("machine") == 183
            and e.get("elf", {}).get("soname") == needed
        ]
        if len(candidates) != 1:
            raise ValueError("LLVM_RUNPATH_PROVIDER_UNKNOWN_OR_AMBIGUOUS:" + needed)
        provider = entries[candidates[0]["path"]]
        if provider.get("uid") != 0 or provider.get("gid") != 0 or provider["mode"] & 0o7022:
            raise ValueError("LLVM_RUNPATH_PROVIDER_PERMISSIONS")
        parent = posixpath.dirname(candidates[0]["path"])
        while parent:
            directory = entries.get(parent, {})
            if (
                directory.get("kind") != "directory"
                or directory.get("uid") != 0
                or directory.get("gid") != 0
                or directory.get("mode", 0o7777) & 0o7022
            ):
                raise ValueError("LLVM_RUNPATH_PROVIDER_PARENT")
            parent = posixpath.dirname(parent)
        providers.append({"needed": needed, **candidates[0]})
    inventory_sha = content_hash(entries)
    return {
        "environment": LLVM_ENVIRONMENT,
        "deb_sha256": artifact_sha,
        "path": member,
        "elf_sha256": digest,
        "DT_RPATH": [],
        "DT_RUNPATH": dynamic["runpath"],
        "DT_NEEDED": dynamic["needed"],
        "SONAME": dynamic["soname"],
        "rootfs_inventory_sha256": inventory_sha,
        "virtual_root": "/__aah_static__/arm64-rootfs/" + inventory_sha,
        "resolved_relative_directory": resolved,
        "directory_state": "MUST_REMAIN_ABSENT_IN_EXACT_VIRTUAL_INVENTORY",
        "checked_parents_and_file": checked,
        "aliases": aliases,
        "providers": providers,
        "runtime_loading_authorized": False,
        "mount_authorized": False,
        "content_exceptions": [],
    }


def accept_llvm_runpath(
    artifact_sha: str, member: str, digest: str, dynamic: dict, entries: dict, approval: dict
) -> dict:
    """Validate the exact subject after the caller verifies external approval."""
    subject = llvm_runpath_subject(artifact_sha, member, digest, dynamic, entries)
    if approval != subject:
        raise ValueError("LLVM_RUNPATH_APPROVAL_SCOPE")
    return {**dynamic, "scoped_runpath_exception": subject}


@dataclass(frozen=True)
class _Policy:
    wheel: str
    environment: str
    root: str
    directory: str
    pins: tuple[tuple[str, str], ...]


def _policy(package: str) -> _Policy:
    if package == "opencv":
        return _Policy(
            WHEEL_SHA,
            ENVIRONMENT,
            VIRTUAL_ROOT,
            "opencv_contrib_python.libs",
            tuple(PINNED_ELFS.items()),
        )
    if package == "pillow":
        return _Policy(
            PILLOW_WHEEL_SHA,
            PILLOW_ENVIRONMENT,
            "/__aah_static__/pillow/" + PILLOW_WHEEL_SHA,
            "pillow.libs",
            tuple(PILLOW_PINNED_ELFS.items()),
        )
    raise ValueError("ARCHIVE_ORIGIN_UNKNOWN_POLICY")


def resolve_origin(member: str, value: str, *, package: str = "opencv") -> str:
    policy = _policy(package)
    path = PurePosixPath(member)
    if (
        path.is_absolute()
        or ".." in path.parts
        or "\x00" in member
        or str(path) != member
        or value != "$ORIGIN"
        or str(path.parent) != policy.directory
    ):
        raise ValueError("OPENCV_ORIGIN_PATH_ESCAPE_OR_SCOPE")
    return posixpath.join(policy.root, str(path.parent))


def archive_mode(info: zipfile.ZipInfo, *, directory=False) -> int:
    mode = info.external_attr >> 16
    if (
        stat.S_IFMT(mode) != (stat.S_IFDIR if directory else stat.S_IFREG)
        or mode & 0o7022  # setid/sticky or group/other writable
        or not mode & 0o400
        or (directory and not mode & 0o100)
    ):
        raise ValueError("OPENCV_ORIGIN_LINK_OR_WRITABLE_MODE")
    return mode


def raw_member_fields(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> dict:
    """Hash all bytes; retain only the existing bounded prefix/dynamic windows."""
    inspection = FileInspection()
    with archive.open(info) as stream:
        while chunk := stream.read(1024**2):
            inspection.consume(chunk)
    fields = elf_dynamic_fields(bytes(inspection.prefix), bytes(inspection.dynamic))
    if fields["status"] == "UNKNOWN_STRING_PREFIX_LIMIT":
        offset, length = fields["string_table_offset"], fields["string_table_bytes"]
        if (
            type(offset) is not int
            or type(length) is not int
            or offset < 0
            or not 0 < length <= 1024**2
            or offset + length > info.file_size
        ):
            raise ValueError("OPENCV_ORIGIN_STRING_RANGE")
        with archive.open(info) as stream:
            remaining = offset
            while remaining:
                raw = stream.read(min(remaining, 1024**2))
                if not raw:
                    raise ValueError("OPENCV_ORIGIN_STRING_TRUNCATED")
                remaining -= len(raw)
            strings = stream.read(length)
        fields = elf_dynamic_fields(
            bytes(inspection.prefix), bytes(inspection.dynamic), external_strings=(offset, strings)
        )
    return {"sha256": inspection.hash.hexdigest(), "size": inspection.offset, "fields": fields}


def constrained_dynamic(fields: dict, member: str, digest: str, *, package: str = "opencv") -> dict:
    """Interpret one pinned bare-origin RPATH without changing the default parser."""
    policy = _policy(package)
    if (
        fields.get("status") != "RAW_DYNAMIC_FIELDS_ONLY"
        or fields.get("machine") != 183
        or dict(policy.pins).get(PurePosixPath(member).name) != digest
    ):
        raise ValueError("OPENCV_ORIGIN_ELF_BINDING")
    resolve_origin(member, "$ORIGIN", package=package)
    text = fields["dynamic_text"]
    rpaths = re.findall(r"\(RPATH\) \[([^\]]*)\]", text)
    if rpaths != ["$ORIGIN"] or "(RUNPATH)" in text:
        raise ValueError("OPENCV_ORIGIN_DYNAMIC_SCOPE")
    # Canonicalize only for validation under this exact archive policy. The
    # recorded RPATH below remains the original bytes' value, never a patch.
    parsed = parse_runtime_dynamic(text.replace("(RPATH) [$ORIGIN]", "(RPATH) [$ORIGIN/]"))
    parsed["rpath"] = ["$ORIGIN"]
    return {
        "status": "STATIC_PARSED",
        "machine": 183,
        "interpreter": fields["interpreter"],
        **parsed,
        "scoped_origin_exception": {
            "environment": policy.environment,
            "resolved_virtual_directory": resolve_origin(member, "$ORIGIN", package=package),
            "runtime_loading_authorized": False,
        },
    }


def analyze(root: Path, row: dict, *, package: str = "opencv") -> dict:
    """Produce a deterministic approval subject from untouched archive bytes."""
    policy = _policy(package)
    if row["sha256"] != policy.wheel:
        raise ValueError("OPENCV_ORIGIN_WHEEL_BINDING")
    source = root.absolute() / row["filename"]
    no_symlink_ancestors(source)
    with regular_file(source.parent, source.name) as body:
        st = os.fstat(body.fileno())
        if (
            st.st_nlink != 1
            or st.st_mode & 0o022
            or st.st_size != row["size_bytes"]
            or hashlib.file_digest(body, "sha256").hexdigest() != policy.wheel
        ):
            raise ValueError("OPENCV_ORIGIN_SOURCE_CHANGED")
        body.seek(0)
        with zipfile.ZipFile(body) as archive:
            infos = archive.infolist()
            if len({i.filename for i in infos}) != len(infos):
                raise ValueError("OPENCV_ORIGIN_DUPLICATE_MEMBER")
            directory = archive.getinfo(policy.directory + "/")
            dir_mode = archive_mode(directory, directory=True)
            catalog = {}
            for info in infos:
                path = PurePosixPath(info.filename)
                if info.is_dir() or path.parent != PurePosixPath(policy.directory):
                    continue
                mode = archive_mode(info)
                raw = raw_member_fields(archive, info)
                catalog[info.filename] = {**raw, "mode": oct(mode)}
            exceptions = []
            for name, digest in sorted(policy.pins):
                member = policy.directory + "/" + name
                entry = catalog[member]
                if entry["sha256"] != digest:
                    raise ValueError("OPENCV_ORIGIN_ELF_SHA")
                parsed = constrained_dynamic(entry["fields"], member, digest, package=package)
                candidates = []
                for needed in parsed["needed"]:
                    candidate = policy.directory + "/" + needed
                    local = catalog.get(candidate)
                    candidates.append(
                        {
                            "needed": needed,
                            "path": candidate if local else None,
                            "sha256": local["sha256"] if local else None,
                            "status": "EXACT_ARCHIVE_MEMBER" if local else "BASE_PROVIDER_UNKNOWN",
                        }
                    )
                exceptions.append(
                    {
                        "path": member,
                        "sha256": digest,
                        "mode": entry["mode"],
                        "DT_RPATH": parsed["rpath"],
                        "DT_RUNPATH": parsed["runpath"],
                        "DT_NEEDED": parsed["needed"],
                        "SONAME": parsed["soname"],
                        "resolved_directory": resolve_origin(member, "$ORIGIN", package=package),
                        "candidates": candidates,
                    }
                )
    parents = []
    for parent in [source.parent, *source.parent.parents]:
        s = parent.stat()
        if s.st_mode & 0o022:
            raise ValueError("OPENCV_ORIGIN_WRITABLE_SOURCE_PARENT")
        parents.append(
            {
                "path": str(parent),
                "uid": s.st_uid,
                "gid": s.st_gid,
                "mode": oct(s.st_mode & 0o777),
                "inode": s.st_ino,
            }
        )
    return {
        "environment": policy.environment,
        "wheel_sha256": policy.wheel,
        "virtual_root": policy.root,
        "source": {
            "path": str(source),
            "uid": st.st_uid,
            "gid": st.st_gid,
            "mode": oct(st.st_mode & 0o777),
            "inode": st.st_ino,
            "device": st.st_dev,
            "nlink": st.st_nlink,
        },
        "source_parents": parents,
        "archive_directory_mode": oct(dir_mode),
        "archive_uid_gid": "UNKNOWN_NOT_STORED_IN_ZIP_MODES",
        "catalog_sha256": content_hash(catalog),
        "exceptions": exceptions,
        "symlink_hardlink": "ZIP_UNIX_TYPES_REGULAR_ONLY_NO_EXTRACTION",
        "writable_paths": "OWNER_WRITABLE_ARCHIVE_FILES_HASH_RECHECKED; NO_EXECUTABLE_SEARCH_DIRECTORY_CREATED",
        "runtime_loading_authorized": False,
        "runtime_mount_uid_gid_immutability": "UNKNOWN_FUTURE_READONLY_MOUNT_CONTRACT_REQUIRED",
        "content_exceptions": [],
    }


def accept(
    fields: dict,
    member: str,
    digest: str,
    *,
    artifact_sha: str,
    approval: dict,
    package: str = "opencv",
) -> dict:
    policy = _policy(package)
    if (
        artifact_sha != policy.wheel
        or approval.get("environment") != policy.environment
        or approval.get("wheel_sha256") != policy.wheel
        or approval.get("virtual_root") != policy.root
        or approval.get("runtime_loading_authorized") is not False
    ):
        raise ValueError("OPENCV_ORIGIN_APPROVAL_SCOPE")
    parsed = constrained_dynamic(fields, member, digest, package=package)
    matches = [r for r in approval["exceptions"] if r["path"] == member]
    if len(matches) != 1 or any(
        matches[0][k] != value
        for k, value in {
            "sha256": digest,
            "DT_RPATH": parsed["rpath"],
            "DT_RUNPATH": parsed["runpath"],
            "DT_NEEDED": parsed["needed"],
            "SONAME": parsed["soname"],
            "resolved_directory": resolve_origin(member, "$ORIGIN", package=package),
        }.items()
    ):
        raise ValueError("OPENCV_ORIGIN_APPROVAL_ELF_SCOPE")
    return parsed
