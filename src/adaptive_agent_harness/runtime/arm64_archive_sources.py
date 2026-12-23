"""Bounded read-only sources for approved ARM64 RootFS placement.

This adapter never extracts archive paths, executes maintainer scripts or loads
guest code. DEB decompression reuses the existing host parser boundary.
"""

import gzip
import hashlib
import io
import lzma
import stat
import tarfile
import zipfile
from pathlib import Path

from adaptive_agent_harness.harness._utils import no_symlink_ancestors
from adaptive_agent_harness.porting.foundation_artifacts import (
    LimitedReader,
    deb_ar_members,
    host_deb_tar,
)
from adaptive_agent_harness.porting.oci_rootfs import image_path
from adaptive_agent_harness.porting.rootfs_io import TimedReader, operation


class Arm64ArchiveSources:
    def __init__(
        self,
        pins: dict,
        *,
        check,
        maximum_tar_bytes=512 * 1024**2,
        deb_backend="host",
        diagnostics=None,
    ):
        self.pins, self.check, self.maximum_tar_bytes = pins, check, maximum_tar_bytes
        if deb_backend not in {"host", "in_process"}:
            raise ValueError("ARM64_DEB_BACKEND")
        self.deb_backend = deb_backend
        self.diagnostics = diagnostics

    def inspect_oci_security_headers(self, archive: str, selected: set[str]) -> dict:
        """Read exact source headers/xattr metadata without setting any host xattr."""
        path, pin = Path(archive), self.pins[archive]
        no_symlink_ancestors(path.absolute())
        before = path.stat()
        if (
            pin["kind"] != "EXISTING_OCI_LAYER_MEMBER"
            or not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_mode & 0o022
        ):
            raise ValueError("ARM64_SECURITY_HEADER_SOURCE")
        with path.open("rb") as body:
            if hashlib.file_digest(body, "sha256").hexdigest() != pin["sha256"]:
                raise ValueError("ARM64_ARCHIVE_SOURCE_SHA")
        found, devices, names = {}, [], set()
        with path.open("rb") as raw:
            magic = raw.read(2)
            raw.seek(0)
            decoded = gzip.GzipFile(fileobj=raw) if magic == b"\x1f\x8b" else raw
            with tarfile.open(
                fileobj=LimitedReader(decoded, self.check, self.maximum_tar_bytes), mode="r|"
            ) as source:
                for item in source:
                    self.check()
                    name = image_path(item.name)
                    if name in names:
                        raise ValueError("ARM64_ARCHIVE_DUPLICATE")
                    names.add(name)
                    if item.isdev():
                        devices.append(name)
                    if name not in selected:
                        continue
                    capability = {
                        k: hashlib.sha256(v.encode()).hexdigest()
                        for k, v in item.pax_headers.items()
                        if "capability" in k.lower()
                    }
                    found[name] = {
                        "kind": "regular"
                        if item.isfile()
                        else "directory"
                        if item.isdir()
                        else "symlink"
                        if item.issym()
                        else "hardlink"
                        if item.islnk()
                        else "special",
                        "mode": item.mode,
                        "uid": item.uid,
                        "gid": item.gid,
                        "bytes": item.size,
                        "target": item.linkname or None,
                        "device": item.isdev(),
                        "capability_metadata": capability,
                        "sha256": hashlib.file_digest(
                            source.extractfile(item), "sha256"
                        ).hexdigest()
                        if item.isfile()
                        else None,
                    }
        fields = (
            "st_ino",
            "st_dev",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
            "st_mode",
            "st_uid",
            "st_gid",
            "st_nlink",
        )
        after = path.stat()
        if any(getattr(before, k) != getattr(after, k) for k in fields) or set(found) != selected:
            raise ValueError("ARM64_SECURITY_HEADER_CHANGED_OR_MISSING")
        return {
            "entries": found,
            "device_nodes_in_scanned_layer": devices,
            "archive_sha256": pin["sha256"],
            "extracted": False,
        }

    def __call__(self, archive: str, selected: set[str]):
        pin = self.pins[archive]
        path = Path(archive)
        no_symlink_ancestors(path.absolute())
        before = path.stat()
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_mode & 0o022:
            raise ValueError("ARM64_ARCHIVE_SOURCE_PERMISSIONS")
        with path.open("rb") as stream:
            digest = hashlib.sha256()
            while True:
                with operation(self.diagnostics, "Archive Read", archive):
                    chunk = stream.read(1024**2)
                if not chunk:
                    break
                self.check()
                with operation(self.diagnostics, "SHA-256", archive):
                    digest.update(chunk)
            if digest.hexdigest() != pin["sha256"]:
                raise ValueError("ARM64_ARCHIVE_SOURCE_SHA")
        if pin["kind"] == "EXISTING_ZIP_MEMBER":
            with zipfile.ZipFile(path) as source:
                names = source.namelist()
                if len(names) != len(set(names)):
                    raise ValueError("ARM64_ARCHIVE_DUPLICATE")
                for name in sorted(selected):
                    self.check()
                    info = source.getinfo(name)
                    mode = info.external_attr >> 16
                    if info.is_dir() or stat.S_ISLNK(mode):
                        raise ValueError("ARM64_ARCHIVE_NON_REGULAR_SOURCE")
                    with source.open(info) as body:
                        yield name, TimedReader(body, self.diagnostics, "Decompression", name)
        elif pin["kind"] == "EXISTING_OCI_LAYER_MEMBER":
            with path.open("rb") as raw:
                magic = raw.read(2)
                raw.seek(0)
                compressed = TimedReader(raw, self.diagnostics, "Archive Read", archive)
                decoded = gzip.GzipFile(fileobj=compressed) if magic == b"\x1f\x8b" else compressed
                decoded = TimedReader(decoded, self.diagnostics, "Decompression", archive)
                with tarfile.open(
                    fileobj=LimitedReader(decoded, self.check, self.maximum_tar_bytes), mode="r|"
                ) as source:
                    yield from self._tar(source, selected)
        elif pin["kind"] == "EXISTING_DEB_DATA_MEMBER":
            if self.deb_backend == "in_process":
                with operation(self.diagnostics, "Archive Read", archive):
                    members = deb_ar_members(
                        path, {"sha256": pin["sha256"], "size_bytes": before.st_size}
                    )
                names = [n for n in members if n.startswith("data.tar")]
                if len(names) != 1 or names[0] not in {"data.tar", "data.tar.gz", "data.tar.xz"}:
                    raise ValueError("ARM64_INPROCESS_DEB_COMPRESSION_UNSUPPORTED")
                name = names[0]
                compressed = io.BytesIO(members[name])
                decoded = (
                    lzma.LZMAFile(compressed)
                    if name.endswith(".xz")
                    else gzip.GzipFile(fileobj=compressed)
                    if name.endswith(".gz")
                    else compressed
                )
                with decoded as body:
                    reader = LimitedReader(
                        TimedReader(body, self.diagnostics, "Decompression", archive),
                        self.check,
                        self.maximum_tar_bytes,
                    )
                    with tarfile.open(fileobj=reader, mode="r|") as source:
                        yield from self._tar(source, selected)
                    while reader.read(1024**2):
                        self.check()
            else:
                with host_deb_tar(path, "data.tar") as body:
                    with tarfile.open(
                        fileobj=LimitedReader(body, self.check, self.maximum_tar_bytes), mode="r|"
                    ) as source:
                        yield from self._tar(source, selected)
        else:
            raise ValueError("ARM64_ARCHIVE_KIND")
        after = path.stat()
        fields = (
            "st_dev",
            "st_ino",
            "st_size",
            "st_mode",
            "st_uid",
            "st_gid",
            "st_nlink",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if any(getattr(before, k) != getattr(after, k) for k in fields):
            raise ValueError("ARM64_ARCHIVE_CHANGED_DURING_PLACEMENT")

    def _tar(self, source, selected):
        inventory, expanded = set(), 0
        for item in source:
            self.check()
            name = image_path(item.name)
            if name in {"", "."}:
                continue
            if name in inventory:
                raise ValueError("ARM64_ARCHIVE_DUPLICATE")
            inventory.add(name)
            expanded += item.size
            if expanded > self.maximum_tar_bytes or len(inventory) > 200000:
                raise ValueError("ARM64_ARCHIVE_EXPANDED_LIMIT")
            if name in selected:
                if not item.isfile():
                    raise ValueError("ARM64_ARCHIVE_NON_REGULAR_SOURCE")
                with source.extractfile(item) as stream:
                    yield name, stream
