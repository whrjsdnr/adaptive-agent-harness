"""Bounded local OCI layout verification; no daemon, registry or archive extractall."""

import hashlib
import json
import os
import re
import stat
import tarfile
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.runtime.oci_io import OCIIOControl


def inspect_quarantined_archive(
    archive: Path,
    expected_digest: str,
    *,
    deadline: float,
    bytes_per_second: int = 4 * 1024**2,
    observe: Callable[[], None] = lambda: None,
) -> dict:
    """Read-only, throttled checksum and OCI-structure diagnosis; never accept/reuse.

    Hash compressed blob ranges during one sequential archive pass. Advisory
    cache release applies only to this read-only file, never global host caches.
    Even a structurally complete archive does not restore an old grant or Ledger.
    """
    if not 0 < bytes_per_second <= 4 * 1024**2 or not re.fullmatch(
        r"sha256:[a-f0-9]{64}", expected_digest
    ):
        raise ValueError("QUARANTINE_INSPECTION_SCOPE_INVALID")
    no_symlink_ancestors(archive)
    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW)
    errors, members, metadata = [], [], {}
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > 4 * 1024**3:
            raise ValueError("QUARANTINE_FILE_IDENTITY_INVALID")
        try:
            with tarfile.open(fileobj=stream, mode="r:") as tar:
                for member in tar:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("QUARANTINE_INSPECTION_DEADLINE")
                    if len(members) >= 256 or member.name in {m.name for m in members}:
                        raise ValueError("QUARANTINE_ARCHIVE_MEMBER_LIMIT")
                    members.append(member)
                    if member.offset_data + member.size > before.st_size:
                        raise ValueError("QUARANTINE_ARCHIVE_TRUNCATED")
                    if (
                        member.name in {"oci-layout", "index.json"}
                        or member.name == "blobs/sha256/" + expected_digest[7:]
                    ):
                        if not member.isfile() or member.size > 1024**2:
                            raise ValueError("QUARANTINE_METADATA_LIMIT")
                        metadata[member.name] = json.load(tar.extractfile(member))
                descriptor = metadata.get("blobs/sha256/" + expected_digest[7:], {}).get(
                    "config", {}
                )
                config_name = "blobs/sha256/" + descriptor.get("digest", "")[7:]
                config_member = next((m for m in members if m.name == config_name), None)
                if (
                    config_member is not None
                    and config_member.isfile()
                    and config_member.size <= 1024**2
                ):
                    metadata["config"] = json.load(tar.extractfile(config_member))
        except (tarfile.TarError, ValueError, OSError) as error:
            errors.append(type(error).__name__ + ":" + str(error))
        ranges = []
        for member in members:
            if member.isdir() and member.name in {"blobs", "blobs/sha256"}:
                continue
            if member.name in {"index.json", "oci-layout", "manifest.json"} and member.isfile():
                continue
            if not member.isfile() or not re.fullmatch(r"blobs/sha256/[0-9a-f]{64}", member.name):
                errors.append("QUARANTINE_UNEXPECTED_MEMBER:" + member.name)
                continue
            ranges.append((member, hashlib.sha256()))
        stream.seek(0)
        h, size, released = hashlib.sha256(), 0, 0
        started = time.monotonic()
        while block := stream.read(1024**2):
            observe()
            if time.monotonic() >= deadline:
                raise TimeoutError("QUARANTINE_INSPECTION_DEADLINE")
            h.update(block)
            end = size + len(block)
            for member, digest in ranges:
                left, right = (
                    max(size, member.offset_data),
                    min(end, member.offset_data + member.size),
                )
                if right > left:
                    digest.update(block[left - size : right - size])
            size = end
            if hasattr(os, "posix_fadvise"):
                try:
                    os.posix_fadvise(fd, size - len(block), len(block), os.POSIX_FADV_DONTNEED)
                    released += len(block)
                except OSError:
                    pass  # Advisory only; no integrity or resource success inferred.
            while (remaining := started + size / bytes_per_second - time.monotonic()) > 0:
                observe()
                if time.monotonic() >= deadline:
                    raise TimeoutError("QUARANTINE_INSPECTION_DEADLINE")
                time.sleep(min(remaining, 0.05))
        after = os.fstat(fd)
        if (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
            before.st_mode,
            before.st_uid,
            before.st_gid,
        ) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
            after.st_mode,
            after.st_uid,
            after.st_gid,
        ):
            raise ValueError("QUARANTINE_ARCHIVE_CHANGED")
    blobs = {member.name[13:]: digest.hexdigest() for member, digest in ranges}
    for wanted, actual in blobs.items():
        if wanted != actual:
            errors.append("QUARANTINE_BLOB_HASH_MISMATCH:" + wanted)
    index = metadata.get("index.json", {})
    manifest = metadata.get("blobs/sha256/" + expected_digest[7:], {})
    if not isinstance(index, dict) or not isinstance(manifest, dict):
        errors.append("QUARANTINE_METADATA_OBJECT_REQUIRED")
        index, manifest = {}, {}
    if (
        metadata.get("oci-layout") != {"imageLayoutVersion": "1.0.0"}
        or len(index.get("manifests", [])) != 1
        or index.get("manifests", [{}])[0].get("digest") != expected_digest
    ):
        errors.append("QUARANTINE_OCI_INDEX_INVALID_OR_MISSING")
    for descriptor in [manifest.get("config", {}), *manifest.get("layers", [])]:
        digest = descriptor.get("digest", "")
        if not digest.startswith("sha256:") or blobs.get(digest[7:]) != digest[7:]:
            errors.append("QUARANTINE_REFERENCED_BLOB_MISSING_OR_INVALID:" + digest)
        member = next((m for m in members if m.name == "blobs/sha256/" + digest[7:]), None)
        if member is None or member.size != descriptor.get("size"):
            errors.append("QUARANTINE_DESCRIPTOR_SIZE_MISMATCH:" + digest)
    return dict(
        archive=str(archive),
        bytes=size,
        sha256=h.hexdigest(),
        blob_count=len(blobs),
        errors=errors,
        integrity_verified=not errors,
        read_only=True,
        rate_limit_bytes_per_second=bytes_per_second,
        cache_advice_bytes=released,
        elapsed_seconds=time.monotonic() - started,
        original_file_unchanged=True,
        reuse_authority=False,
        historical_failure_reclassified=False,
        manifest=manifest,
        config=metadata.get("config"),
        blob_ranges={m.name[13:]: {"offset": m.offset_data, "size": m.size} for m, _ in ranges},
        identity={
            "device": after.st_dev,
            "inode": after.st_ino,
            "size": after.st_size,
            "mtime_ns": after.st_mtime_ns,
            "ctime_ns": after.st_ctime_ns,
            "mode": stat.S_IMODE(after.st_mode),
            "uid": after.st_uid,
            "gid": after.st_gid,
        },
    )


def verify_oci_layout(
    root: Path, digest: str, *, deadline: float, io_control: OCIIOControl | None = None
) -> dict:
    no_symlink_ancestors(root)
    if io_control is not None and io_control.deadline > deadline:
        raise ValueError("OCI_IO_DEADLINE_SCOPE")
    if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
        raise ValueError("OCI_DIGEST_INVALID")

    def blob(descriptor, *, decode=False):
        name = descriptor["digest"]
        if re.fullmatch(r"sha256:[0-9a-f]{64}", name) is None:
            raise ValueError("OCI_DESCRIPTOR_INVALID")
        path = root / "blobs/sha256" / name[7:]
        no_symlink_ancestors(path)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_uid != os.getuid()
                or before.st_size > 4 * 1024**3
            ):
                raise ValueError("OCI_BLOB_IDENTITY_INVALID")
            h = hashlib.sha256()
            phase = (
                io_control.phase("OCI_METADATA_HASH" if decode else "OCI_LAYER_HASH")
                if io_control
                else nullcontext()
            )
            with phase:
                for chunk in iter(
                    lambda: stream.read(io_control.chunk if io_control else 1024**2), b""
                ):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("OCI_VERIFY_DEADLINE")
                    h.update(chunk)
                    if io_control:
                        io_control.advance(len(chunk))
                        io_control.release_read_cache(
                            stream, stream.tell() - len(chunk), len(chunk)
                        )
                after = os.fstat(stream.fileno())
                if (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_ino,
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                ):
                    raise ValueError("OCI_BLOB_CHANGED")
                if h.hexdigest() != name[7:] or before.st_size != descriptor.get(
                    "size", before.st_size
                ):
                    raise ValueError("OCI_BLOB_HASH_MISMATCH")
            if decode:
                if before.st_size > 1024**2:
                    raise ValueError("OCI_JSON_SIZE_LIMIT")
                stream.seek(0)
                return json.load(stream)
        return before.st_size

    layout = json.loads(read_regular(root, "oci-layout", 1024, reject_hardlinks=True)[0])
    index = json.loads(read_regular(root, "index.json", 65536, reject_hardlinks=True)[0])
    if layout != {"imageLayoutVersion": "1.0.0"} or len(index.get("manifests", [])) != 1:
        raise ValueError("OCI_LAYOUT_INDEX_INVALID")
    descriptor = index["manifests"][0]
    if descriptor.get("digest") != digest:
        raise ValueError("OCI_BASE_DIGEST_CHANGED")
    manifest = blob(descriptor, decode=True)
    config = blob(manifest["config"], decode=True)
    layers = manifest.get("layers", [])
    if (
        config.get("architecture") != "amd64"
        or config.get("os") != "linux"
        or not 1 <= len(layers) <= 128
        or len(config.get("rootfs", {}).get("diff_ids", [])) != len(layers)
    ):
        raise ValueError("OCI_BASE_CONFIG_INVALID")
    total = sum(blob(layer) for layer in layers)
    return dict(
        manifest_digest=digest,
        config_digest=manifest["config"]["digest"],
        rootfs_diff_ids=config["rootfs"]["diff_ids"],
        layers=len(layers),
        layer_bytes=total,
    )


def stage_oci_archive(
    archive: Path,
    destination: Path,
    digest: str,
    *,
    deadline: float,
    io_control: OCIIOControl | None = None,
) -> dict:
    """Copy only OCI metadata/blobs into a new owned directory, verifying every digest."""
    no_symlink_ancestors(archive)
    no_symlink_ancestors(destination)
    destination.mkdir(mode=0o700)
    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != os.getuid():
            raise ValueError("OCI_ARCHIVE_IDENTITY_INVALID")
        # New controlled path accepts raw OCI tar only; never inflate an archive wrapper.
        with tarfile.open(fileobj=stream, mode="r:" if io_control else "r") as tar:
            members = []
            for member in tar:
                members.append(member)
                if len(members) > 256:
                    raise ValueError("OCI_ARCHIVE_DUPLICATE_OR_COUNT")
                if io_control:
                    io_control.check()
            if len(members) > 256 or len({m.name for m in members}) != len(members):
                raise ValueError("OCI_ARCHIVE_DUPLICATE_OR_COUNT")
            total = 0
            for member in members:
                if time.monotonic() >= deadline:
                    raise TimeoutError("OCI_STAGING_DEADLINE")
                if member.isdir() and member.name in {"blobs", "blobs/sha256"}:
                    continue
                if member.name == "manifest.json" and member.isfile():
                    continue  # Docker's legacy companion is not an OCI input.
                if not member.isfile() or not (
                    member.name in {"oci-layout", "index.json"}
                    or re.fullmatch(r"blobs/sha256/[0-9a-f]{64}", member.name)
                ):
                    raise ValueError("OCI_ARCHIVE_PATH_OR_LINK_DENIED")
                total += member.size
                if member.size > 4 * 1024**3 or total > 4 * 1024**3:
                    raise ValueError("OCI_ARCHIVE_SIZE_LIMIT")
                target = destination / member.name
                target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                h = hashlib.sha256()
                with tar.extractfile(member) as source, target.open("xb") as output:
                    os.chmod(target, 0o600)
                    with io_control.phase("OCI_CHUNK_COPY") if io_control else nullcontext():
                        for chunk in iter(
                            lambda: source.read(io_control.chunk if io_control else 1024**2), b""
                        ):
                            if time.monotonic() >= deadline:
                                raise TimeoutError("OCI_STAGING_DEADLINE")
                            output.write(chunk)
                            h.update(chunk)
                            if io_control:
                                io_control.advance(len(chunk))
                                io_control.release_read_cache(
                                    stream,
                                    member.offset_data + source.tell() - len(chunk),
                                    len(chunk),
                                )
                        if io_control:
                            output.flush()
                            os.fsync(output.fileno())
                            io_control.release_read_cache(output, 0, output.tell())
                if member.name.startswith("blobs/") and h.hexdigest() != target.name:
                    raise ValueError("OCI_STAGED_BLOB_HASH_MISMATCH")
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise ValueError("OCI_ARCHIVE_CHANGED")
    return verify_oci_layout(destination, digest, deadline=deadline, io_control=io_control)


def bind_existing_local_base(root: Path, digest: str, prior_receipt: Path) -> dict:
    """Cheap metadata binding only. Fresh layer hashes are mandatory before Buildx."""
    no_symlink_ancestors(root)
    no_symlink_ancestors(prior_receipt)
    if root.resolve() != root or prior_receipt.resolve() != prior_receipt:
        raise ValueError("OCI_REUSE_ABSOLUTE_PATH_REQUIRED")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("OCI_DIGEST_INVALID")
    raw = read_regular(prior_receipt.parent, prior_receipt.name, 1024**2, reject_hardlinks=True)[0]
    prior = json.loads(raw)
    index = json.loads(read_regular(root, "index.json", 65536, reject_hardlinks=True)[0])
    if (
        len(index.get("manifests", [])) != 1
        or index["manifests"][0]["digest"] != digest
        or prior["manifest_digest"] != digest
    ):
        raise ValueError("OCI_REUSE_MANIFEST_CHANGED")
    mraw = read_regular(root, "blobs/sha256/" + digest[7:], 1024**2, reject_hardlinks=True)[0]
    if hashlib.sha256(mraw).hexdigest() != digest[7:]:
        raise ValueError("OCI_REUSE_MANIFEST_CHANGED")
    manifest = json.loads(mraw)
    config_desc = manifest["config"]
    craw = read_regular(
        root, "blobs/sha256/" + config_desc["digest"][7:], 1024**2, reject_hardlinks=True
    )[0]
    config = json.loads(craw)
    if (
        hashlib.sha256(craw).hexdigest() != config_desc["digest"][7:]
        or prior["config_digest"] != config_desc["digest"]
        or prior["rootfs_diff_ids"] != config["rootfs"]["diff_ids"]
        or config.get("architecture") != "amd64"
        or config.get("os") != "linux"
    ):
        raise ValueError("OCI_REUSE_CONFIG_CHANGED")
    expected = {"oci-layout", "index.json", "blobs/sha256/" + digest[7:]}
    descriptors = [config_desc, *manifest["layers"]]
    for desc in descriptors:
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", desc["digest"]):
            raise ValueError("OCI_DESCRIPTOR_INVALID")
        expected.add("blobs/sha256/" + desc["digest"][7:])
    metadata = {}
    for file in root.rglob("*"):
        if file.is_symlink():
            raise ValueError("OCI_REUSE_LINK_REJECTED")
        if not file.is_file():
            continue
        info = file.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError("OCI_REUSE_FILE_IDENTITY")
        metadata[str(file.relative_to(root))] = {
            "dev": info.st_dev,
            "ino": info.st_ino,
            "bytes": info.st_size,
            "mtime_ns": info.st_mtime_ns,
            "ctime_ns": info.st_ctime_ns,
            "mode": stat.S_IMODE(info.st_mode),
            "uid": info.st_uid,
            "gid": info.st_gid,
        }
    if set(metadata) != expected or any(
        metadata["blobs/sha256/" + d["digest"][7:]]["bytes"] != d["size"] for d in descriptors
    ):
        raise ValueError("OCI_REUSE_FILESET_OR_SIZE")
    return {
        "root": str(root),
        "digest": digest,
        "prior_receipt": str(prior_receipt),
        "prior_receipt_sha256": hashlib.sha256(raw).hexdigest(),
        "files": metadata,
        "fresh_layer_verification_required": True,
        "export_required": False,
        "copy_required": False,
        "direct_Docker_image_store": False,
        "authority": False,
    }


def verify_local_base_binding(binding: dict, *, deadline: float, io_control: OCIIOControl) -> dict:
    """Revalidate immutable inputs and fresh hashes; does not resume a past session."""
    root, receipt = Path(binding["root"]), Path(binding["prior_receipt"])
    try:
        if bind_existing_local_base(root, binding["digest"], receipt) != binding:
            raise ValueError("OCI_REUSE_BINDING_CHANGED")
        proof = verify_oci_layout(root, binding["digest"], deadline=deadline, io_control=io_control)
        if bind_existing_local_base(root, binding["digest"], receipt) != binding:
            raise ValueError("OCI_REUSE_BINDING_CHANGED_DURING_VERIFY")
    except BaseException as error:
        error.oci_io_diagnostics = io_control.report()
        raise
    return {
        **proof,
        "fresh_hashes_verified": True,
        "exported_bytes": 0,
        "copied_bytes": 0,
        "decompressed_bytes": 0,
        "io": io_control.report(),
    }


def repair_bridge_layout_config(
    root: Path,
    source: dict,
    base: dict,
    run_id: str,
    library_path: str,
    tag: str,
    *,
    deadline: float,
    io_control: OCIIOControl | None = None,
) -> dict:
    """Modify metadata in a NEW staged layout only; all installed layer blobs stay intact.

    The caller must stage into its new session directory, never an old artifact.
    This function has no daemon/network side effects and does not accept an image.
    """
    from adaptive_agent_harness.porting.bridge_integration import (
        bridge_runtime_config,
        normalized_image_config,
    )

    if not re.fullmatch(r"aah-ros-gz-bridge:[a-z0-9-]+", tag):
        raise ValueError("BRIDGE_CONFIG_TAG_INVALID")
    digest = source["Descriptor"]["digest"]
    proof = verify_oci_layout(root, digest, deadline=deadline, io_control=io_control)
    manifest_path = root / "blobs/sha256" / digest[7:]
    manifest = json.loads(read_regular(root, str(manifest_path.relative_to(root)), 1024**2)[0])
    config_path = "blobs/sha256/" + manifest["config"]["digest"][7:]
    config = json.loads(read_regular(root, config_path, 1024**2)[0])
    if (
        source["Architecture"] != base["Architecture"]
        or source.get("Os") != base.get("Os")
        or config["architecture"] != source["Architecture"]
        or config["os"] != source["Os"]
        or config["rootfs"]["diff_ids"] != source["RootFS"]["Layers"]
        or source["RootFS"]["Layers"][:-1] != base["RootFS"]["Layers"]
        or normalized_image_config(config["config"]) != normalized_image_config(source["Config"])
    ):
        raise ValueError("BRIDGE_CONFIG_SOURCE_IDENTITY_OR_LINEAGE")
    old_layers = json.loads(json.dumps(manifest["layers"]))
    config["config"] = bridge_runtime_config(base, run_id, library_path)
    # No filesystem layer, runtime process, package installation or compression is added.
    config.setdefault("history", []).append(
        {"created_by": "AAH reviewed Bridge config-only recovery", "empty_layer": True}
    )

    def put_blob(value):
        raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        name = hashlib.sha256(raw).hexdigest()
        with (root / "blobs/sha256" / name).open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        return "sha256:" + name, len(raw)

    new_config, config_size = put_blob(config)
    manifest["config"] = {**manifest["config"], "digest": new_config, "size": config_size}
    new_manifest, manifest_size = put_blob(manifest)
    index = json.loads(read_regular(root, "index.json", 65536)[0])
    index["manifests"] = [
        {
            **index["manifests"][0],
            "digest": new_manifest,
            "size": manifest_size,
            "annotations": {
                "org.opencontainers.image.ref.name": tag,
                "io.containerd.image.name": "docker.io/library/" + tag,
            },
        }
    ]
    # New layout only; retain old index bytes as evidence rather than overwrite them.
    (root / "index.json").rename(root / "source-index.json")
    with (root / "index.json").open("x") as stream:
        json.dump(index, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    for directory in (root / "blobs/sha256", root):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    if manifest["layers"] != old_layers or config["rootfs"]["diff_ids"] != proof["rootfs_diff_ids"]:
        raise ValueError("BRIDGE_CONFIG_LAYER_CHANGED")
    return {
        "source_manifest_digest": digest,
        "manifest_digest": new_manifest,
        "config_digest": new_config,
        "rootfs_diff_ids": proof["rootfs_diff_ids"],
        "layers": old_layers,
        "runtime_config": config["config"],
        "layer_bytes_changed": 0,
        "new_filesystem_layers": 0,
        "installation_invocations": 0,
    }


def pack_repaired_oci_layout(
    root: Path, output: Path, digest: str, *, deadline: float, io_control: OCIIOControl
) -> dict:
    """Pack only the reachable verified graph, streaming unchanged layer blobs."""
    proof = verify_oci_layout(root, digest, deadline=deadline, io_control=io_control)
    manifest_name = "blobs/sha256/" + digest[7:]
    manifest = json.loads(read_regular(root, manifest_name, 1024**2)[0])
    names = [
        "oci-layout",
        "index.json",
        manifest_name,
        "blobs/sha256/" + proof["config_digest"][7:],
    ]
    names += ["blobs/sha256/" + layer["digest"][7:] for layer in manifest["layers"]]
    no_symlink_ancestors(output)
    with output.open("xb") as destination, tarfile.open(fileobj=destination, mode="w|") as tar:
        with io_control.phase("CONFIG_ONLY_ARCHIVE_PACK"):
            for name in dict.fromkeys(names):
                no_symlink_ancestors(root / name)
                with os.fdopen(os.open(root / name, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("OCI_PACK_FILE_IDENTITY")
                    member = tarfile.TarInfo(name)
                    member.size, member.mode = info.st_size, 0o600
                    checksum = hashlib.sha256()

                    class Reader:
                        def __init__(self, source, digest):
                            self.source, self.digest = source, digest

                        def read(self, size):
                            data = self.source.read(min(size, io_control.chunk))
                            self.digest.update(data)
                            io_control.advance(len(data))
                            io_control.release_read_cache(
                                self.source, self.source.tell() - len(data), len(data)
                            )
                            return data

                    tar.addfile(member, Reader(stream, checksum))
                    after = os.fstat(stream.fileno())
                    if (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                        after.st_ino,
                        after.st_size,
                        after.st_mtime_ns,
                        after.st_ctime_ns,
                    ) or (name.startswith("blobs/") and checksum.hexdigest() != Path(name).name):
                        raise ValueError("OCI_PACK_FILE_CHANGED_OR_HASH")
            destination.flush()
            os.fsync(destination.fileno())
            io_control.release_read_cache(destination, 0, destination.tell())
    with output.open("rb") as finalized:
        os.fsync(finalized.fileno())
    fd = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return {**proof, "archive_bytes": output.stat().st_size, "layer_recompression": False}


def metadata_fork_oci_layout(root, destination, digest, *, deadline, io_control):
    """Fork a verified layout privately: reflink where supported, bounded copy otherwise.

    Never hardlink or mutate the retained source. No extraction, compression, registry
    or archive export. Fallback bytes and memory/PSI remain in OCIIOControl evidence.
    """
    import errno
    import fcntl

    verify_oci_layout(root, digest, deadline=deadline, io_control=io_control)
    no_symlink_ancestors(destination)
    destination.mkdir(mode=0o700)
    for file in sorted(root.rglob("*")):
        if not file.is_file():
            continue
        relative = file.relative_to(root)
        if str(relative) not in {"index.json", "oci-layout"} and not re.fullmatch(
            r"blobs/sha256/[a-f0-9]{64}", str(relative)
        ):
            raise ValueError("OCI_FORK_UNEXPECTED_FILE")
        no_symlink_ancestors(file)
        target = destination / relative
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with file.open("rb") as src, target.open("xb") as dst:
            with io_control.phase("OCI_PRIVATE_FORK"):
                try:
                    fcntl.ioctl(dst.fileno(), 0x40049409, src.fileno())  # Linux FICLONE
                    io_control.check()
                except OSError as exc:
                    if exc.errno not in {errno.EOPNOTSUPP, errno.EXDEV, errno.ENOTTY, errno.EINVAL}:
                        raise
                    for chunk in iter(lambda: src.read(io_control.chunk), b""):
                        dst.write(chunk)
                        io_control.advance(len(chunk))
                        io_control.release_read_cache(src, src.tell() - len(chunk), len(chunk))
                dst.flush()
                os.fsync(dst.fileno())
                io_control.release_read_cache(dst, 0, dst.tell())
    verify_oci_layout(destination, digest, deadline=deadline, io_control=io_control)
    return destination


def verify_oci_archive_graph(
    archive: Path,
    expected_sha256: str,
    expected_bytes: int,
    source: dict,
    base: dict,
    *,
    deadline: float,
    bytes_per_second=2 * 1024**2,
    observe=lambda: None,
) -> dict:
    """One read-only pass over all archive bytes/blobs; never stage or modify layers."""
    from adaptive_agent_harness.porting.bridge_integration import normalized_image_config

    proof = inspect_quarantined_archive(
        archive,
        source["Descriptor"]["digest"],
        deadline=deadline,
        bytes_per_second=bytes_per_second,
        observe=observe,
    )
    no_symlink_ancestors(archive)
    current = archive.lstat()
    if (
        current.st_dev,
        current.st_ino,
        current.st_size,
        current.st_mtime_ns,
        current.st_ctime_ns,
    ) != (
        proof["identity"]["device"],
        proof["identity"]["inode"],
        proof["identity"]["size"],
        proof["identity"]["mtime_ns"],
        proof["identity"]["ctime_ns"],
    ):
        raise ValueError("OCI_ARCHIVE_IDENTITY_CHANGED")
    if (
        not proof["integrity_verified"]
        or proof["sha256"] != expected_sha256
        or proof["bytes"] != expected_bytes
    ):
        raise ValueError("OCI_ARCHIVE_GRAPH_HASH_OR_SIZE:" + json.dumps(proof["errors"]))
    manifest, config = proof["manifest"], proof["config"]
    if (
        not isinstance(config, dict)
        or manifest.get("schemaVersion") != 2
        or config.get("architecture") != source.get("Architecture")
        or config.get("os") != source.get("Os")
        or config.get("architecture") != "amd64"
        or config.get("os") != "linux"
        or not 1 <= len(manifest.get("layers", [])) <= 128
        or config.get("rootfs", {}).get("diff_ids") != source["RootFS"]["Layers"]
        or len(manifest["layers"]) != len(config["rootfs"]["diff_ids"])
        or source["RootFS"]["Layers"][:-1] != base["RootFS"]["Layers"]
        or normalized_image_config(config.get("config", {}))
        != normalized_image_config(source["Config"])
    ):
        raise ValueError("OCI_ARCHIVE_CONFIG_OR_LINEAGE")
    return {
        **proof,
        "archive_graph_verified": True,
        "source_image_id": source["Id"],
        "manifest_digest": source["Descriptor"]["digest"],
        "config_digest": manifest["config"]["digest"],
        "rootfs_diff_ids": config["rootfs"]["diff_ids"],
        "base_image_id": base["Id"],
        "staged_layer_bytes": 0,
        "decompressed_layer_bytes": 0,
        "reuse_authority": False,
        "reuse_eligibility": "verified immutable read-only archive ranges; new execution approval still required",
    }


def verify_archive_identity(stream, proof):
    before = os.fstat(stream.fileno())
    identity = {
        "device": before.st_dev,
        "inode": before.st_ino,
        "size": before.st_size,
        "mtime_ns": before.st_mtime_ns,
        "ctime_ns": before.st_ctime_ns,
        "mode": stat.S_IMODE(before.st_mode),
        "uid": before.st_uid,
        "gid": before.st_gid,
    }
    path = Path(proof["archive"])
    no_symlink_ancestors(path)
    visible = path.lstat()
    if (
        not proof.get("archive_graph_verified")
        or identity != proof["identity"]
        or not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or (visible.st_dev, visible.st_ino) != (before.st_dev, before.st_ino)
    ):
        raise ValueError("OCI_ARCHIVE_IDENTITY_CHANGED")


def verify_bridge_load_archive(
    archive,
    packed,
    metadata,
    source_proof,
    base,
    owner,
    tag,
    library_path,
    *,
    deadline,
    observe=lambda: None,
):
    """Verify a completed prior pack, without claiming it was loaded by the Engine."""
    from adaptive_agent_harness.porting.bridge_integration import bridge_runtime_config

    expected = bridge_runtime_config(base, owner, library_path)
    if (
        not source_proof.get("archive_graph_verified")
        or not packed.get("layers_unchanged")
        or metadata["layers"] != source_proof["manifest"]["layers"]
        or metadata["rootfs_diff_ids"] != source_proof["rootfs_diff_ids"]
        or metadata["runtime_config"] != expected
        or packed["manifest_digest"] != metadata["manifest_digest"]
        or packed["config_digest"] != metadata["config_digest"]
    ):
        raise ValueError("OCI_LOAD_ARTIFACT_PROVENANCE")
    config = json.loads(metadata["files"]["blobs/sha256/" + packed["config_digest"][7:]])
    manifest = json.loads(metadata["files"]["blobs/sha256/" + packed["manifest_digest"][7:]])
    index = json.loads(metadata["files"]["index.json"])
    if (
        hashlib.sha256(
            metadata["files"]["blobs/sha256/" + packed["config_digest"][7:]].encode()
        ).hexdigest()
        != packed["config_digest"][7:]
        or config["config"] != expected
        or manifest["layers"] != metadata["layers"]
        or index["manifests"][0]["annotations"]["io.containerd.image.name"]
        != "docker.io/library/" + tag
    ):
        raise ValueError("OCI_LOAD_ARTIFACT_METADATA")
    projected = {
        "Id": source_proof["source_image_id"],
        "Architecture": "amd64",
        "Os": "linux",
        "Descriptor": {"digest": packed["manifest_digest"]},
        "Config": expected,
        "RootFS": {"Layers": source_proof["rootfs_diff_ids"]},
    }
    proof = verify_oci_archive_graph(
        archive,
        packed["archive_sha256"],
        packed["archive_bytes"],
        projected,
        base,
        deadline=deadline,
        observe=observe,
    )
    if proof["config_digest"] != packed["config_digest"]:
        raise ValueError("OCI_LOAD_ARTIFACT_CONFIG_DIGEST")
    return {
        **proof,
        "prepared_load_artifact": True,
        "artifact_owner_run_id": owner,
        "artifact_tag": tag,
        "expected_runtime_config": expected,
        "source_archive_sha256": source_proof["sha256"],
        "configuration_origin": "REPAIRED_METADATA_NOT_ACCEPTED_ENGINE_IMAGE",
    }


def bridge_archive_metadata(
    proof: dict, base: dict, run_id: str, tag: str, library_path: str
) -> dict:
    """Produce only new JSON bytes; retain verified layer ranges in the original archive."""
    import copy

    from adaptive_agent_harness.porting.bridge_integration import bridge_runtime_config

    if (
        not proof.get("archive_graph_verified")
        or proof["base_image_id"] != base["Id"]
        or not re.fullmatch(r"aah-ros-gz-bridge:[a-z0-9-]+", tag)
    ):
        raise ValueError("OCI_ARCHIVE_METADATA_SCOPE")
    no_symlink_ancestors(Path(proof["archive"]))
    with os.fdopen(os.open(proof["archive"], os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        verify_archive_identity(stream, proof)
    config = copy.deepcopy(proof["config"])
    config["config"] = bridge_runtime_config(base, run_id, library_path)
    config.setdefault("history", []).append(
        {"created_by": "AAH archive range config-only recovery", "empty_layer": True}
    )
    manifest = copy.deepcopy(proof["manifest"])

    def encode(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()

    craw = encode(config)
    cdigest = "sha256:" + hashlib.sha256(craw).hexdigest()
    manifest["config"] = {**manifest["config"], "digest": cdigest, "size": len(craw)}
    mraw = encode(manifest)
    mdigest = "sha256:" + hashlib.sha256(mraw).hexdigest()
    index = {
        "schemaVersion": 2,
        "manifests": [
            {
                "mediaType": manifest["mediaType"],
                "digest": mdigest,
                "size": len(mraw),
                "annotations": {
                    "org.opencontainers.image.ref.name": tag,
                    "io.containerd.image.name": "docker.io/library/" + tag,
                },
            }
        ],
    }
    return {
        "manifest_digest": mdigest,
        "config_digest": cdigest,
        "runtime_config": config["config"],
        "rootfs_diff_ids": config["rootfs"]["diff_ids"],
        "layers": manifest["layers"],
        "files": {
            "oci-layout": encode({"imageLayoutVersion": "1.0.0"}).decode(),
            "index.json": encode(index).decode(),
            "blobs/sha256/" + cdigest[7:]: craw.decode(),
            "blobs/sha256/" + mdigest[7:]: mraw.decode(),
        },
        "layer_bytes_written_to_metadata": 0,
        "source_archive_sha256": proof["sha256"],
    }


def pack_bridge_archive_ranges(
    proof: dict, metadata: dict, output: Path, *, io_control: OCIIOControl
) -> dict:
    """One necessary output tar, no staging/fork/decompression; fsync cache in bounded batches."""
    import io

    no_symlink_ancestors(Path(proof["archive"]))
    no_symlink_ancestors(output)
    if (
        metadata["source_archive_sha256"] != proof["sha256"]
        or metadata["layers"] != proof["manifest"]["layers"]
    ):
        raise ValueError("OCI_ARCHIVE_PACK_LAYER_CHANGED")
    files = metadata["files"]
    manifest_name = "blobs/sha256/" + metadata["manifest_digest"][7:]
    config_name = "blobs/sha256/" + metadata["config_digest"][7:]
    if set(files) != {"oci-layout", "index.json", manifest_name, config_name}:
        raise ValueError("OCI_ARCHIVE_METADATA_FILESET")
    for name in (manifest_name, config_name):
        if hashlib.sha256(files[name].encode()).hexdigest() != Path(name).name:
            raise ValueError("OCI_ARCHIVE_METADATA_HASH")
    manifest = json.loads(files[manifest_name])
    config = json.loads(files[config_name])
    index = json.loads(files["index.json"])
    if (
        manifest["layers"] != metadata["layers"]
        or manifest["config"]["digest"] != metadata["config_digest"]
        or manifest["config"]["size"] != len(files[config_name].encode())
        or config["rootfs"]["diff_ids"] != proof["rootfs_diff_ids"]
        or config["config"] != metadata["runtime_config"]
        or index["manifests"][0]["digest"] != metadata["manifest_digest"]
        or index["manifests"][0]["size"] != len(files[manifest_name].encode())
    ):
        raise ValueError("OCI_ARCHIVE_METADATA_GRAPH")
    output_hash = hashlib.sha256()
    with (
        os.fdopen(os.open(proof["archive"], os.O_RDONLY | os.O_NOFOLLOW), "rb") as src,
        output.open("xb") as dst,
    ):
        verify_archive_identity(src, proof)

        class Output:
            def __init__(self):
                self.size = self.synced = 0

            def write(self, raw):
                io_control.check()
                dst.write(raw)
                output_hash.update(raw)
                self.size += len(raw)
                if self.size - self.synced >= 16 * 1024**2:
                    dst.flush()
                    os.fsync(dst.fileno())
                    io_control.release_read_cache(dst, self.synced, self.size - self.synced)
                    self.synced = self.size
                return len(raw)

            def flush(self):
                dst.flush()

        sink = Output()
        with (
            io_control.phase("OCI_ARCHIVE_RANGE_PACK"),
            tarfile.open(fileobj=sink, mode="w|") as tar,
        ):
            for name, raw in metadata["files"].items():
                raw = raw.encode()
                info = tarfile.TarInfo(name)
                info.size = len(raw)
                info.mode = 0o600
                tar.addfile(info, io.BytesIO(raw))
            for layer in metadata["layers"]:
                name = "blobs/sha256/" + layer["digest"][7:]
                location = proof["blob_ranges"][layer["digest"][7:]]
                if (
                    location["size"] != layer["size"]
                    or location["offset"] + location["size"] > proof["bytes"]
                ):
                    raise ValueError("OCI_ARCHIVE_RANGE_INVALID")
                src.seek(location["offset"])
                checksum = hashlib.sha256()
                left = location["size"]

                class Reader:
                    def __init__(self, remaining, digest):
                        self.remaining, self.digest = remaining, digest

                    def read(self, amount):
                        raw = src.read(min(amount, io_control.chunk, self.remaining))
                        self.remaining -= len(raw)
                        self.digest.update(raw)
                        io_control.advance(len(raw))
                        io_control.release_read_cache(src, src.tell() - len(raw), len(raw))
                        return raw

                info = tarfile.TarInfo(name)
                info.size = left
                info.mode = 0o600
                reader = Reader(left, checksum)
                tar.addfile(info, reader)
                if reader.remaining or checksum.hexdigest() != layer["digest"][7:]:
                    raise ValueError("OCI_ARCHIVE_RANGE_HASH_MISMATCH")
        dst.flush()
        os.fsync(dst.fileno())
        io_control.release_read_cache(dst, 0, dst.tell())
        verify_archive_identity(src, proof)
    fd = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return {
        "archive_bytes": output.stat().st_size,
        "archive_sha256": output_hash.hexdigest(),
        "manifest_digest": metadata["manifest_digest"],
        "config_digest": metadata["config_digest"],
        "layers_unchanged": True,
        "staging_copy_bytes": 0,
        "decompressed_bytes": 0,
        "intermediate_layer_copies": 0,
    }
