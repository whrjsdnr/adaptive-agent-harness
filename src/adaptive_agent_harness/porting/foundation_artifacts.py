"""Static acquisition checks for pinned OCI blobs and a host QEMU DEB.

No extraction into a RootFS, image assembly, package installation or guest execution.
"""

import gzip
import hashlib
import io
import json
import lzma
import posixpath
import struct
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

from adaptive_agent_harness.porting.oci_rootfs import FileInspection, apply_layer, image_path

MAX_EXPANDED = 1024**3


@contextmanager
def host_deb_tar(path: Path, prefix: str):
    """Use the installed host parser for zstd; never invoke a package script.

    Same dpkg-deb static-read boundary as bridge_integration, with streaming
    rather than an unbounded capture of all guest executables.
    """
    flag = "--ctrl-tarfile" if prefix == "control.tar" else "--fsys-tarfile"
    with tempfile.TemporaryFile() as errors:
        child = subprocess.Popen(
            ["/usr/bin/dpkg-deb", flag, str(path.absolute())],
            cwd=path.absolute().parent,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=errors,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
        )
        try:
            yield child.stdout
            if child.wait(timeout=10) != 0:
                errors.seek(0)
                raise ValueError(
                    "FOUNDATION_HOST_DEB_DECOMPRESSION_FAILED:"
                    + errors.read(4096).decode(errors="replace")
                )
        finally:
            if child.stdout:
                child.stdout.close()
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


class LimitedReader:
    """Bound decompression before tarfile allocates extended-header contents."""

    def __init__(self, stream, check, maximum=MAX_EXPANDED):
        self.stream, self.check, self.maximum = stream, check, maximum
        self.used = 0
        self.digest = hashlib.sha256()

    def read(self, size=-1):
        self.check()
        data = self.stream.read(
            min(1024**2, self.maximum - self.used + 1, size if size >= 0 else 1024**2)
        )
        self.used += len(data)
        if self.used > self.maximum:
            raise ValueError("FOUNDATION_EXPANSION_LIMIT")
        self.digest.update(data)
        return data


def inspect_tar(
    reader: LimitedReader, *, layer=0, file_policy=None, file_prefix_limit=4 * 1024**2
) -> list[tuple[str, dict]]:
    changes = []
    with tarfile.open(fileobj=reader, mode="r|") as archive:
        for member in archive:
            name = image_path(member.name)
            if name == ".":
                continue
            if len(changes) >= 100000 or member.size > 256 * 1024**2:
                raise ValueError("FOUNDATION_TAR_MEMBER_LIMIT")
            kind = (
                "regular"
                if member.isfile()
                else "directory"
                if member.isdir()
                else "symlink"
                if member.issym()
                else "hardlink"
                if member.islnk()
                else "special"
            )
            if kind == "special" and not posixpath.basename(name).startswith(".wh."):
                raise ValueError("FOUNDATION_SPECIAL_FILE")
            item = {
                "kind": kind,
                "mode": member.mode,
                "uid": member.uid,
                "gid": member.gid,
                "layer": layer,
            }
            if kind in {"symlink", "hardlink"}:
                target = member.linkname
                if "\x00" in target or "\\" in target:
                    raise ValueError("FOUNDATION_LINK_PATH")
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
                if resolved == ".." or resolved.startswith("../"):
                    raise ValueError("FOUNDATION_LINK_ESCAPE")
                item["target"] = image_path(target) if kind == "hardlink" else target
            if kind == "regular":
                inspection = FileInspection(file_prefix_limit)
                with archive.extractfile(member) as stream:
                    while data := stream.read(1024**2):
                        reader.check()
                        inspection.consume(data)
                item.update(inspection.result())
                if file_policy is not None:
                    item.update(file_policy(name, inspection))
                prefix = inspection.prefix
                if prefix[:6] == b"\x7fELF\x02\x01" and len(prefix) >= 64:
                    offset = struct.unpack_from("<Q", prefix, 32)[0]
                    size, count = struct.unpack_from("<HH", prefix, 54)
                    if size == 56 and count <= 128 and offset + size * count <= len(prefix):
                        item["elf_program_headers"] = {
                            "machine": struct.unpack_from("<H", prefix, 18)[0],
                            "object_type": struct.unpack_from("<H", prefix, 16)[0],
                            "types": [
                                struct.unpack_from("<I", prefix, offset + size * n)[0]
                                for n in range(count)
                            ],
                        }
            changes.append((name, item))
            archive.members.clear()
    # Include tar padding/trailing bytes in DiffID and the expansion bound.
    while reader.read(1024**2):
        pass
    return changes


def verify_manifest(manifest: bytes, candidate: dict) -> dict:
    descriptor = candidate["manifest"]
    if (
        len(manifest) != descriptor["size_bytes"]
        or hashlib.sha256(manifest).hexdigest() != descriptor["digest"][7:]
    ):
        raise ValueError("FOUNDATION_MANIFEST_SHA_SIZE")
    body = json.loads(manifest)
    expected = candidate["blobs"]
    actual = [body.get("config", {})] + body.get("layers", [])
    if body.get("schemaVersion") != 2 or len(actual) != len(expected):
        raise ValueError("FOUNDATION_MANIFEST_SCHEMA")
    for got, want in zip(actual, expected, strict=True):
        if (got.get("digest"), got.get("size"), got.get("mediaType")) != (
            want["digest"],
            want["size_bytes"],
            want["media_type"],
        ):
            raise ValueError("FOUNDATION_MANIFEST_DESCRIPTOR_MISMATCH")
    return body


def verify_oci_documents(manifest: bytes, config: bytes, candidate: dict) -> dict:
    verify_manifest(manifest, candidate)
    expected = candidate["blobs"]
    config_descriptor = expected[0]
    if (
        len(config) != config_descriptor["size_bytes"]
        or hashlib.sha256(config).hexdigest() != config_descriptor["digest"][7:]
    ):
        raise ValueError("FOUNDATION_CONFIG_SHA_SIZE")
    value = json.loads(config)
    diffids = value.get("rootfs", {}).get("diff_ids", [])
    if value.get("architecture") != "arm64" or value.get("os") != "linux":
        raise ValueError("FOUNDATION_CONFIG_ARCHITECTURE")
    if value.get("rootfs", {}).get("type") != "layers" or len(diffids) != len(expected) - 1:
        raise ValueError("FOUNDATION_CONFIG_DIFFIDS")
    return value


def inspect_base(root: Path, candidate: dict, check=lambda: None) -> dict:
    config = verify_oci_documents(
        (root / "manifest").read_bytes(), (root / "config").read_bytes(), candidate
    )
    entries, layers = {}, []
    expanded = 0
    for index, descriptor in enumerate(candidate["blobs"][1:]):
        path = root / f"layer-{index}"
        with path.open("rb") as stream:
            if (
                path.stat().st_size != descriptor["size_bytes"]
                or hashlib.file_digest(stream, "sha256").hexdigest() != descriptor["digest"][7:]
            ):
                raise ValueError("FOUNDATION_LAYER_SHA_SIZE")
            stream.seek(0)
            with gzip.GzipFile(fileobj=stream) as uncompressed:
                reader = LimitedReader(uncompressed, check, MAX_EXPANDED - expanded)
                changes = inspect_tar(reader, layer=index)
        expanded += reader.used
        digest = "sha256:" + reader.digest.hexdigest()
        if digest != config["rootfs"]["diff_ids"][index]:
            raise ValueError("FOUNDATION_DIFFID_MISMATCH")
        entries = apply_layer(entries, changes)
        if len(entries) > 100000:
            raise ValueError("FOUNDATION_ROOTFS_ENTRY_LIMIT")
        layers.append({"index": index, "diff_id": digest, "expanded_bytes": reader.used})
    return {
        "status": "OCI_STATIC_BYTES_AND_VIRTUAL_ROOTFS_VERIFIED",
        "architecture": config["architecture"],
        "os": config["os"],
        "config": config.get("config", {}),
        "layers": layers,
        "entries": entries,
        "runtime_executed": False,
        "loader_execution_verified": False,
        "package_content_and_runtime_rpath_approval": "NOT_GRANTED",
    }


def deb_ar_members(path: Path, candidate: dict) -> dict[str, bytes]:
    """Authenticate a small DEB envelope before its inert tar streams are read."""
    from adaptive_agent_harness.harness._utils import read_regular

    if path.stat().st_size != candidate["size_bytes"] or candidate["size_bytes"] > 32 * 1024**2:
        raise ValueError("FOUNDATION_QEMU_DEB_SHA_SIZE")
    raw, _ = read_regular(path.parent, path.name, 32 * 1024**2, reject_hardlinks=True)
    if (
        len(raw) != candidate["size_bytes"]
        or hashlib.sha256(raw).hexdigest() != candidate["sha256"]
    ):
        raise ValueError("FOUNDATION_QEMU_DEB_SHA_SIZE")
    if raw[:8] != b"!<arch>\n":
        raise ValueError("FOUNDATION_DEB_AR_HEADER")
    offset, members = 8, {}
    while offset < len(raw):
        header = raw[offset : offset + 60]
        if len(header) != 60 or header[58:] != b"`\n":
            raise ValueError("FOUNDATION_DEB_AR_MEMBER")
        name, size = header[:16].decode().strip().rstrip("/"), int(header[48:58])
        offset += 60
        if size < 0 or offset + size > len(raw) or name in members or len(members) >= 3:
            raise ValueError("FOUNDATION_DEB_AR_BOUNDS")
        members[name] = raw[offset : offset + size]
        offset += size + size % 2
    if members.get("debian-binary") != b"2.0\n" or offset != len(raw):
        raise ValueError("FOUNDATION_DEB_VERSION_OR_PADDING")
    return members


def inspect_qemu_deb(path: Path, candidate: dict, check=lambda: None) -> dict:
    """Read ar/control/data as inert streams; do not run maintainer scripts or ELF."""
    members = deb_ar_members(path, candidate)
    selected = {}
    for prefix, maximum in (("control.tar", 4 * 1024**2), ("data.tar", 768 * 1024**2)):
        names = [
            name
            for name in members
            if name in {prefix + ".xz", prefix + ".gz", prefix + ".zst", prefix}
        ]
        if len(names) != 1:
            raise ValueError("FOUNDATION_DEB_TAR_REQUIRED")
        name = names[0]
        stream = io.BytesIO(members[name])
        expanded = (
            lzma.LZMAFile(stream)
            if name.endswith(".xz")
            else gzip.GzipFile(fileobj=stream)
            if name.endswith(".gz")
            else stream
        )
        with host_deb_tar(path, prefix) if name.endswith(".zst") else expanded as decoded:
            if prefix == "control.tar":
                reader = LimitedReader(decoded, check, maximum)
                with tarfile.open(fileobj=reader, mode="r|") as archive:
                    for member in archive:
                        if (
                            member.name in {"control", "./control"}
                            and member.isfile()
                            and member.size <= 65536
                        ):
                            selected["control"] = archive.extractfile(member).read().decode()
                        archive.members.clear()
            else:
                selected["files"] = dict(inspect_tar(LimitedReader(decoded, check, maximum)))
    from adaptive_agent_harness.porting.apt_repository import parse_deb822

    records = parse_deb822(selected.get("control", "").encode())
    if len(records) != 1 or any(
        records[0].get(k) != v
        for k, v in {
            "Package": "qemu-user-static",
            "Version": candidate["version"],
            "Architecture": "amd64",
        }.items()
    ):
        raise ValueError("FOUNDATION_DEB_CONTROL_IDENTITY")
    native = selected["files"].get("usr/bin/qemu-aarch64-static", {})
    elf = native.get("elf_program_headers", {})
    dynamic = native.get("elf", {})
    # Static PIE uses PT_DYNAMIC for self-relocation. It must still have no
    # external DT_NEEDED/PT_INTERP, proven by parsed fields rather than a name.
    dynamic_present = 2 in elf.get("types", [])
    if (
        native.get("kind") != "regular"
        or elf.get("machine") != 62
        or 3 in elf.get("types", [])
        or (
            dynamic_present
            and (elf.get("object_type") != 3 or dynamic.get("status") != "STATIC_PARSED")
        )
        or (not dynamic_present and dynamic.get("status") != "NO_DYNAMIC")
        or dynamic.get("needed")
        or dynamic.get("interpreter")
    ):
        raise ValueError("FOUNDATION_QEMU_STATIC_HOST_ELF_REQUIRED")
    return {
        "control": records[0],
        "binary": native,
        "binary_path_in_deb": "usr/bin/qemu-aarch64-static",
        "linkage": "STATIC_PIE_NO_NEEDED_NO_INTERP"
        if dynamic_present
        else "STATIC_NO_DYNAMIC_SEGMENT",
        "executed": False,
        "installed": False,
    }
