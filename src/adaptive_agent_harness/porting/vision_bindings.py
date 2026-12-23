"""Read-only dependency bindings to a previously verified image or local RECORD.

No Docker, extraction of native files, installation or payload execution.
"""

import base64
import csv
import gzip
import hashlib
import io
import os
import posixpath
import tarfile
from email.parser import BytesParser
from pathlib import Path

from adaptive_agent_harness.contracts.base import content_hash
from adaptive_agent_harness.contracts.environment import DistributionMetadata
from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import read_regular
from adaptive_agent_harness.porting.local_oci import verify_archive_identity
from adaptive_agent_harness.porting.oci_rootfs import FileInspection, image_path
from adaptive_agent_harness.porting.wheel_policy import authorize_packaging_content
from adaptive_agent_harness.runtime.oci_io import OCIIOControl

TEXT = {
    ".py",
    ".pyi",
    ".h",
    ".hpp",
    ".c",
    ".cc",
    ".cpp",
    ".rs",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".cfg",
    ".ini",
    ".md",
    ".pth",
}


def capture_image_members(
    proof: dict, entries: dict, wanted: set[str], prefixes: list[str], io_control: OCIIOControl
) -> tuple[dict, dict, list[str]]:
    """Read selected source bytes from final-layer owners; no full graph re-verification."""
    captured, checked, findings = {}, {}, []
    layers = sorted({entries[p]["layer"] for p in wanted})
    with os.fdopen(os.open(proof["archive"], os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
        verify_archive_identity(source, proof)
        for layer in layers:
            blob = proof["manifest"]["layers"][layer]
            loc = proof["blob_ranges"][blob["digest"][7:]]
            source.seek(loc["offset"])
            left = loc["size"]

            class Compressed:
                def read(self, amount=-1):
                    nonlocal left
                    size = min(left, 1024**2, amount if amount >= 0 else 1024**2)
                    offset = source.tell()
                    raw = source.read(size)
                    left -= len(raw)
                    if size and not raw:
                        raise ValueError("BINDING_TRUNCATED_LAYER")
                    io_control.advance(len(raw))
                    io_control.release_read_cache(source, offset, len(raw))
                    return raw

            with (
                io_control.phase("SELECTED_RUNTIME_BINDING_LAYER_" + str(layer)),
                gzip.GzipFile(fileobj=Compressed()) as expanded,
            ):
                with tarfile.open(fileobj=expanded, mode="r|") as archive:
                    for member in archive:
                        name = image_path(member.name)
                        selected = name in wanted or any(name.startswith(p) for p in prefixes)
                        expected = entries.get(name)
                        if (
                            selected
                            and expected
                            and expected.get("layer") == layer
                            and member.isfile()
                        ):
                            if expected["kind"] != "regular" or member.size != expected["size"]:
                                raise ValueError("BINDING_IMAGE_MEMBER_TYPE_SIZE")
                            h, md5, count = hashlib.sha256(), hashlib.md5(), 0
                            keep = bytearray()
                            text = Path(name).suffix.lower() in TEXT
                            retain = name in wanted or text
                            if retain and member.size > 16 * 1024**2:
                                raise ValueError("BINDING_CAPTURE_LIMIT")
                            with archive.extractfile(member) as body:
                                while chunk := body.read(1024**2):
                                    h.update(chunk)
                                    md5.update(chunk)
                                    count += len(chunk)
                                    if retain:
                                        keep.extend(chunk)
                            if h.hexdigest() != expected["sha256"] or count != expected["size"]:
                                raise ValueError("BINDING_IMAGE_FILE_CHANGED")
                            checked[name] = {
                                "sha256": h.hexdigest(),
                                "md5": md5.hexdigest(),
                                "bytes": count,
                            }
                            if name in wanted:
                                captured[name] = bytes(keep)
                            if text:
                                try:
                                    authorize_packaging_content(
                                        name,
                                        bytes(keep),
                                        name="image-runtime",
                                        version="snapshot",
                                        wheel_sha256=proof["sha256"],
                                        runtime_sha256=None,
                                    )
                                except ValueError:
                                    findings.append(name)
                        archive.members.clear()
        verify_archive_identity(source, proof)
    if set(captured) != set(wanted):
        raise ValueError("BINDING_CAPTURE_INCOMPLETE")
    return captured, checked, findings


def bind_image_record(
    entries: dict,
    site: str,
    info: str,
    record: bytes,
    metadata: bytes,
    wheel: bytes,
    image_sha: str,
) -> dict:
    """Bind installed RECORD SHA256 entries to a verified virtual RootFS snapshot."""
    msg = BytesParser().parsebytes(metadata)
    files, skipped, seen = {}, [], set()
    for path, digest, size in csv.reader(io.StringIO(record.decode())):
        if path in seen or path.startswith("/") or "\\" in path:
            raise ValueError("BINDING_RECORD_PATH_OR_DUPLICATE")
        seen.add(path)
        target = posixpath.normpath(site + "/" + path)
        if target.startswith("../") or target not in entries:
            raise ValueError("BINDING_RECORD_TARGET_MISSING")
        item = entries[target]
        if not digest:
            if not path.endswith((".pyc", ".dist-info/RECORD")):
                raise ValueError("BINDING_RECORD_UNHASHED")
            skipped.append(target)
            continue
        expected = "sha256=" + base64.urlsafe_b64encode(
            bytes.fromhex(item.get("sha256", ""))
        ).decode().rstrip("=")
        if item["kind"] != "regular" or digest != expected or int(size) != item["size"]:
            raise ValueError("BINDING_RECORD_HASH")
        files[target] = {"sha256": item["sha256"], "bytes": item["size"], "elf": item.get("elf")}
    for suffix, body in [("METADATA", metadata), ("WHEEL", wheel)]:
        name = site + "/" + info + "/" + suffix
        if name not in files or files[name]["sha256"] != hashlib.sha256(body).hexdigest():
            raise ValueError("BINDING_METADATA_RECORD_MISMATCH")
    return {
        "name": msg["Name"],
        "version": msg["Version"],
        "requires_python": msg.get("Requires-Python"),
        "requirements": msg.get_all("Requires-Dist", []),
        "WHEEL": wheel.decode(),
        "metadata_sha256": hashlib.sha256(metadata).hexdigest(),
        "RECORD_sha256": hashlib.sha256(record).hexdigest(),
        "files": files,
        "skipped": skipped,
        "source_image_sha256": image_sha,
        "kind": "OCI_INSTALLED_RECORD",
        "execution_verified": False,
    }


def bind_local_record(site: Path, info: str) -> dict:
    """Hash a local runtime subset against original RECORD; never reuse a whole venv."""
    record, _ = read_regular(site, info + "/RECORD", 4 * 1024**2, reject_hardlinks=True)
    files, skipped, findings, seen = {}, [], [], set()
    for name, digest, size in csv.reader(io.StringIO(record.decode())):
        if name in seen:
            raise ValueError("BINDING_RECORD_DUPLICATE")
        seen.add(name)
        if not digest or name.startswith("../"):
            if not digest and not name.endswith((".pyc", ".dist-info/RECORD")):
                raise ValueError("BINDING_RECORD_UNHASHED")
            skipped.append(name)
            continue
        algorithm, expected = digest.split("=", 1)
        if algorithm != "sha256":
            raise ValueError("BINDING_RECORD_ALGORITHM")
        with regular_file(site, name) as source:
            before = os.fstat(source.fileno())
            h = hashlib.sha256()
            native = FileInspection() if ".so" in Path(name).name else None
            body = bytearray()
            text = Path(name).suffix.lower() in TEXT
            keep = text or name.endswith(("/METADATA", "/WHEEL"))
            if keep and before.st_size > 16 * 1024**2:
                raise ValueError("BINDING_TEXT_LIMIT")
            count = 0
            while chunk := source.read(1024**2):
                h.update(chunk)
                if native is not None:
                    native.consume(chunk)
                count += len(chunk)
                if keep:
                    body.extend(chunk)
            after = os.fstat(source.fileno())
            visible = (site / name).lstat()
            if (visible.st_dev, visible.st_ino) != (after.st_dev, after.st_ino):
                raise ValueError("BINDING_SOURCE_PATH_REPLACED")
            if (before.st_ino, before.st_mtime_ns, before.st_ctime_ns, before.st_size) != (
                after.st_ino,
                after.st_mtime_ns,
                after.st_ctime_ns,
                after.st_size,
            ):
                raise ValueError("BINDING_SOURCE_REPLACED")
            if base64.urlsafe_b64encode(h.digest()).decode().rstrip(
                "="
            ) != expected or count != int(size):
                raise ValueError("BINDING_LOCAL_RECORD_HASH")
            if before.st_nlink != 1:
                raise ValueError("BINDING_SOURCE_HARDLINK")
            if text:
                try:
                    authorize_packaging_content(
                        name,
                        bytes(body),
                        name="local-runtime",
                        version="snapshot",
                        wheel_sha256=hashlib.sha256(record).hexdigest(),
                        runtime_sha256=None,
                    )
                except ValueError:
                    findings.append(name)
            files[name] = {
                "sha256": h.hexdigest(),
                "elf": native.result().get("elf") if native is not None else None,
                "source_device": before.st_dev,
                "source_inode": before.st_ino,
                "source_mtime_ns": before.st_mtime_ns,
                "source_ctime_ns": before.st_ctime_ns,
                "bytes": count,
                "mode": before.st_mode & 0o777,
                "uid": before.st_uid,
                "gid": before.st_gid,
            }
    metadata, _ = read_regular(site, info + "/METADATA", 2 * 1024**2, reject_hardlinks=True)
    wheel, _ = read_regular(site, info + "/WHEEL", 65536, reject_hardlinks=True)
    for suffix, body in [("METADATA", metadata), ("WHEEL", wheel)]:
        if files[info + "/" + suffix]["sha256"] != hashlib.sha256(body).hexdigest():
            raise ValueError("BINDING_METADATA_CHANGED")
    current_record, _ = read_regular(site, info + "/RECORD", 4 * 1024**2, reject_hardlinks=True)
    if record != current_record:
        raise ValueError("BINDING_RECORD_CHANGED_DURING_SCAN")
    msg = BytesParser().parsebytes(metadata)
    return {
        "name": msg["Name"],
        "version": msg["Version"],
        "requires_python": msg.get("Requires-Python"),
        "requirements": msg.get_all("Requires-Dist", []),
        "WHEEL": wheel.decode(),
        "metadata_sha256": hashlib.sha256(metadata).hexdigest(),
        "RECORD_sha256": hashlib.sha256(record).hexdigest(),
        "files": files,
        "skipped": skipped,
        "content_findings": findings,
        "kind": "LOCAL_RECORD_SUBSET",
        "publisher_authentication": "UNKNOWN_LOCAL_FILE_CONSISTENCY_ONLY",
        "new_environment_reuse_approved": False,
        "execution_verified": False,
    }


def bound_metadata(binding: dict, reference: str) -> DistributionMetadata:
    """Only static resolution accepts this explicit artifact binding, never installation."""
    if not binding.get("files") or not binding.get("metadata_sha256"):
        raise ValueError("BINDING_FILES_AND_METADATA_REQUIRED")
    return DistributionMetadata(
        name=binding["name"],
        version=binding["version"],
        requires_python=binding["requires_python"],
        requirements=tuple(binding["requirements"]),
        sha256=binding["metadata_sha256"],
        reference=reference,
        origin="BOUND_RUNTIME",
        artifact_binding_sha256=content_hash(binding),
    )


def bind_dpkg_subset(
    entries: dict,
    checked: dict,
    md5sums: bytes,
    metadata_path: str,
    metadata: bytes,
    installed: dict,
    source_image_sha: str,
    prefixes: tuple[str, ...],
) -> dict:
    """Bind Debian-owned runtime files; absence of a Wheel RECORD is explicit."""
    if installed.get("Status") != "install ok installed":
        raise ValueError("BINDING_DPKG_NOT_INSTALLED")
    files = {}
    for line in md5sums.decode().splitlines():
        digest, name = line.split(maxsplit=1)
        if not any(name.startswith(p) for p in prefixes):
            continue
        if name not in checked or checked[name]["md5"] != digest:
            raise ValueError("BINDING_DPKG_MD5_MISMATCH")
        item = entries[name]
        if checked[name]["sha256"] != item["sha256"]:
            raise ValueError("BINDING_DPKG_SHA_MISMATCH")
        files[name] = {"sha256": item["sha256"], "bytes": item["size"], "elf": item.get("elf")}
    if (
        metadata_path not in files
        or files[metadata_path]["sha256"] != hashlib.sha256(metadata).hexdigest()
    ):
        raise ValueError("BINDING_DPKG_METADATA_NOT_OWNED")
    msg = BytesParser().parsebytes(metadata)
    return {
        "name": msg["Name"],
        "version": msg["Version"],
        "requires_python": msg.get("Requires-Python"),
        "requirements": msg.get_all("Requires-Dist", []),
        "metadata_sha256": hashlib.sha256(metadata).hexdigest(),
        "files": files,
        "kind": "OCI_DPKG_RUNTIME_SUBSET",
        "RECORD": "NOT_PRESENT_DEBIAN_PACKAGE",
        "dpkg_package": installed,
        "source_image_sha256": source_image_sha,
        "dpkg_md5sums_sha256": hashlib.sha256(md5sums).hexdigest(),
        "execution_verified": False,
    }


def binding_abi(binding: dict, python_version: str = "3.12.3", glibc_minor: int = 39) -> dict:
    """Target-tag/static ELF checks; a compatible tag never proves dynamic loading."""
    from packaging.specifiers import SpecifierSet
    from packaging.tags import compatible_tags, cpython_tags, parse_tag

    platforms = [f"manylinux_2_{v}_x86_64" for v in range(5, glibc_minor + 1)] + [
        "manylinux2014_x86_64",
        "linux_x86_64",
    ]
    tags = set(cpython_tags((3, 12), platforms=platforms)) | set(
        compatible_tags((3, 12), interpreter="cp312", platforms=platforms)
    )
    declared = set()
    for line in binding.get("WHEEL", "").splitlines():
        if line.startswith("Tag: "):
            declared |= parse_tag(line[5:])
    if declared and not declared.intersection(tags):
        raise ValueError("BINDING_PYTHON_ABI_TAG_MISMATCH")
    if binding.get("requires_python") and python_version not in SpecifierSet(
        binding["requires_python"]
    ):
        raise ValueError("BINDING_REQUIRES_PYTHON_MISMATCH")
    native = [{"path": p, **v["elf"]} for p, v in binding["files"].items() if v.get("elf")]
    if any(n.get("machine") is not None and n["machine"] != 62 for n in native):
        raise ValueError("BINDING_ELF_ARCHITECTURE_MISMATCH")
    return {
        "declared_tags": sorted(map(str, declared)),
        "target_tag_compatible": bool(declared),
        "native": native,
        "architecture_unknown": [n["path"] for n in native if n.get("machine") is None],
        "static_dynamic_contract_unknown": [
            n["path"] for n in native if n["status"] != "STATIC_PARSED"
        ],
        "actual_import_or_dlopen": "NOT_RUN",
        "native_ABI_verified": False,
    }


def installed_status(raw: bytes | str) -> dict:
    """dpkg captured text and raw files share the existing bytes parser contract."""
    from adaptive_agent_harness.porting.apt_repository import parse_deb822

    payload = raw.encode("utf-8") if isinstance(raw, str) else raw
    return {
        r["Package"]: r for r in parse_deb822(payload) if r.get("Status") == "install ok installed"
    }


def verify_static_lock(path: Path, expected_sha256: str) -> dict:
    """Read-only restoration of a pinned static Lock, not a live-session resume."""
    import json

    from adaptive_agent_harness.porting.vision_packaging import verify_pandas_runtime_payload

    raw, _ = read_regular(path.parent, path.name, 16 * 1024**2, reject_hardlinks=True)
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("STATIC_LOCK_HASH_CHANGED")
    lock = json.loads(raw)
    if (
        lock["protocol"] != "VISION_STATIC_ARTIFACT_LOCK_V1"
        or lock["resolver"]["status"] != "SATISFIABLE"
        or lock["resolver"]["reasons"]
    ):
        raise ValueError("STATIC_LOCK_CLOSURE_INCOMPLETE")
    versions = {p["name"]: p["version"] for p in lock["packages"]}
    if len(versions) != len(lock["packages"]) or versions != lock["resolver"]["selected_versions"]:
        raise ValueError("STATIC_LOCK_VERSION_MISMATCH")
    for item in lock["packages"]:
        source = Path(item.get("artifact_path") or item["binding_path"])
        with regular_file(source.parent, source.name) as stream:
            if (
                os.fstat(stream.fileno()).st_nlink != 1
                or hashlib.file_digest(stream, "sha256").hexdigest() != item["artifact_sha256"]
            ):
                raise ValueError("STATIC_LOCK_ARTIFACT_CHANGED")
        if item.get("projection"):
            p = item["projection"]
            verify_pandas_runtime_payload(Path(p["path"]), p["manifest_sha256"])
    if lock["runtime_verified"] or lock["execution_authorized"]:
        raise ValueError("STATIC_LOCK_CANNOT_CLAIM_RUNTIME_OR_EXECUTION")
    return {
        "verified": True,
        "read_only": True,
        "packages": len(versions),
        "lock_sha256": expected_sha256,
        "runtime_verified": False,
        "execution_authorized": False,
    }
