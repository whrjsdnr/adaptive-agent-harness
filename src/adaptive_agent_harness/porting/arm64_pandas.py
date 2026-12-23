"""Bound ARM pandas inert projection checks, never installation or import authority."""

import base64
import csv
import hashlib
import io
import json
import os
import stat
import zipfile
from pathlib import Path, PurePosixPath

from adaptive_agent_harness.data.local import regular_file
from adaptive_agent_harness.harness._utils import no_symlink_ancestors, read_regular
from adaptive_agent_harness.porting.vision_packaging import verify_pandas_runtime_payload
from adaptive_agent_harness.porting.wheel_policy import authorize_packaging_content

SOURCE_SHA = "1cb51fe389360f3b5a4d57dbd2848a5f033350336ca3b340d1c53a1fad33bcad"
PAYLOAD_SHA = "0bbd0c04aec42b2d472e7605bbec637896650474a3c17cde8cb6fc751234c508"
MANIFEST_SHA = "66f3db42571be3e9e00352edbe13b4daa7f9c191745d457c7078d7a1a758f7b2"
ENVIRONMENT = "ARM64_PANDAS_ARCHIVE_STATIC_REUSE_ONLY_V1"
PAYLOAD_ROOT = Path(
    "artifacts/phase17-r6-opencv-rpath-recovery-20261029/review-final/"
    "post-live-diagnostics/pandas-runtime-projection"
)
BLOCKER = "CONTENT_POLICY_REJECTED:pandas/tests/io/formats/style/test_html.py"


def validate_partition(manifest: dict, original_record: bytes) -> None:
    """Bind retained and excluded bytes to the unmodified publisher RECORD."""
    rows = list(csv.reader(io.StringIO(original_record.decode())))
    inventory = {}
    for row in rows:
        if len(row) != 3 or row[0] in inventory:
            raise ValueError("ARM_PANDAS_RECORD_DUPLICATE_OR_FORMAT")
        inventory[row[0]] = row[1:]
    retained, excluded = manifest["files"], manifest["excluded"]
    if set(retained) & set(excluded) or set(retained) | set(excluded) != set(inventory):
        raise ValueError("ARM_PANDAS_RECORD_PARTITION")
    prefix = "pandas-2.2.2.dist-info/"
    if (
        not {prefix + "METADATA", prefix + "WHEEL", prefix + "LICENSE", "pandas/__init__.py"}
        <= retained.keys()
    ):
        raise ValueError("ARM_PANDAS_REQUIRED_FILES")
    for name, entry in {**retained, **excluded}.items():
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\x00" in name or str(path) != name:
            raise ValueError("ARM_PANDAS_PATH_ESCAPE")
        should_exclude = name.startswith("pandas/tests/") or name == prefix + "RECORD"
        if (name in excluded) != should_exclude:
            raise ValueError("ARM_PANDAS_EXCLUSION_SCOPE")
        digest, size = inventory[name]
        if name == prefix + "RECORD":
            if (
                digest
                or size
                or entry["sha256"] != hashlib.sha256(original_record).hexdigest()
                or entry["bytes"] != len(original_record)
            ):
                raise ValueError("ARM_PANDAS_ORIGINAL_RECORD")
            continue
        expected = "sha256=" + base64.urlsafe_b64encode(
            bytes.fromhex(entry["sha256"])
        ).decode().rstrip("=")
        if digest != expected or size != str(entry["bytes"]):
            raise ValueError("ARM_PANDAS_RECORD_MEMBER_BINDING")


def inspect_projection(
    source_root: Path, source_report: dict, *, payload_root: Path = PAYLOAD_ROOT
) -> tuple[dict, dict]:
    """Recheck original, RECORD partition, inert ZIP and all native identities."""
    artifact = source_report["artifact"]
    if (
        artifact["name"] != "pandas"
        or artifact["version"] != "2.2.2"
        or artifact["sha256"] != SOURCE_SHA
        or source_report["static_artifact_verified"] is not False
        or source_report["policy_findings"] != [BLOCKER]
        or not source_report["record"]["record_valid"]
        or len(source_report["native_files"]) != 44
        or any(
            n["elf"]["status"] != "STATIC_PARSED" or n["elf"]["machine"] != 183
            for n in source_report["native_files"]
        )
    ):
        raise ValueError("ARM_PANDAS_SOURCE_POLICY_OR_NATIVE")
    from adaptive_agent_harness.contracts.environment import WheelArtifact
    from adaptive_agent_harness.porting.build_backends import verify_record_stream

    verify_record_stream(source_root, WheelArtifact.model_validate(artifact))
    payload_root = payload_root.absolute()
    no_symlink_ancestors(payload_root)
    proof = verify_pandas_runtime_payload(payload_root, MANIFEST_SHA)
    raw, _ = read_regular(payload_root, "manifest.json", 2 * 1024**2, reject_hardlinks=True)
    manifest = json.loads(raw)
    if (
        manifest["source_wheel"]["sha256"] != SOURCE_SHA
        or manifest["payload_sha256"] != PAYLOAD_SHA
        or len(manifest["files"]) != 396
        or len(manifest["excluded"]) != 1533
        or manifest["direct_pandas_tests_imports"]
        or manifest["retained_content_policy"] != "PASS_NO_EXCEPTIONS"
    ):
        raise ValueError("ARM_PANDAS_PROJECTION_IDENTITY")
    record, _ = read_regular(
        payload_root, "original-RECORD.csv", 2 * 1024**2, reject_hardlinks=True
    )
    validate_partition(manifest, record)
    with (
        regular_file(source_root.absolute(), artifact["filename"]) as source,
        zipfile.ZipFile(source) as original,
    ):
        if original.read("pandas-2.2.2.dist-info/RECORD") != record:
            raise ValueError("ARM_PANDAS_PUBLISHER_RECORD_CHANGED")
    identities = []
    payload_bytes = None
    for name in ("manifest.json", "runtime.zip", "original-RECORD.csv"):
        with regular_file(payload_root, name) as body:
            s = os.fstat(body.fileno())
            if s.st_size > 128 * 1024**2:
                raise ValueError("ARM_PANDAS_SOURCE_SIZE")
            raw = body.read(128 * 1024**2 + 1)
        expected_sha = {
            "manifest.json": MANIFEST_SHA,
            "runtime.zip": PAYLOAD_SHA,
            "original-RECORD.csv": manifest["original_RECORD_sha256"],
        }[name]
        if hashlib.sha256(raw).hexdigest() != expected_sha:
            raise ValueError("ARM_PANDAS_SOURCE_HASH_CHANGED")
        if stat.S_IMODE(s.st_mode) != 0o444 or s.st_uid != os.getuid() or s.st_nlink != 1:
            raise ValueError("ARM_PANDAS_SOURCE_PERMISSIONS")
        if name == "runtime.zip":
            payload_bytes = raw
        identities.append(
            {
                "path": str(payload_root / name),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size_bytes": len(raw),
                "inode": s.st_ino,
                "device": s.st_dev,
                "uid": s.st_uid,
                "gid": s.st_gid,
                "mode": "0444",
                "nlink": s.st_nlink,
            }
        )
    with zipfile.ZipFile(io.BytesIO(payload_bytes)) as archive:
        for member in archive.infolist():
            if member.external_attr >> 16 != stat.S_IFREG | 0o444:
                raise ValueError("ARM_PANDAS_ZIP_PERMISSION_OR_LINK")
            if member.file_size > 16 * 1024**2:
                raise ValueError("ARM_PANDAS_MEMBER_LIMIT")
            if Path(member.filename).suffix.lower() in {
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
            }:
                authorize_packaging_content(
                    member.filename,
                    archive.read(member),
                    name="pandas",
                    version="2.2.2",
                    wheel_sha256=SOURCE_SHA,
                    runtime_sha256=None,
                )
    for native in source_report["native_files"]:
        if manifest["files"].get(native["path"], {}).get("sha256") != native["sha256"]:
            raise ValueError("ARM_PANDAS_NATIVE_NOT_RETAINED")
    parents = []
    for parent in [payload_root, *payload_root.parents]:
        s = parent.stat()
        if s.st_mode & 0o022:
            raise ValueError("ARM_PANDAS_WRITABLE_PARENT")
        parents.append(
            {
                "path": str(parent),
                "mode": oct(stat.S_IMODE(s.st_mode)),
                "uid": s.st_uid,
                "gid": s.st_gid,
                "inode": s.st_ino,
            }
        )
    scope = {
        "environment": ENVIRONMENT,
        "package": "pandas",
        "version": "2.2.2",
        "architecture": "aarch64",
        "python": "CPython3.12_STATIC_TAG_ONLY",
        "source_wheel_sha256": SOURCE_SHA,
        "manifest_sha256": MANIFEST_SHA,
        "payload_sha256": PAYLOAD_SHA,
        "files": 396,
        "excluded": 1533,
        "source_files": identities,
        "source_parents": parents,
        "virtual_root": "/__aah_static__/pandas/" + PAYLOAD_SHA,
        "mount": "NONE_AUTHORIZED_ARCHIVE_INSPECTION_ONLY",
        "runtime_mount_uid_gid": "UNKNOWN_SEPARATE_APPROVAL_REQUIRED",
        "content_policy": "PASS_RETAINED_NO_EXCEPTIONS",
        "original_wheel_content": "BLOCKED",
        "runtime_loading_authorized": False,
    }
    report = {
        **source_report,
        "artifact_form": "PANDAS_RUNTIME_PROJECTION",
        "original_wheel_static_artifact_verified": False,
        "original_wheel_policy_findings": source_report["policy_findings"],
        "policy_findings": [],
        "static_artifact_verified": True,
        "payload": proof,
        "projection_scope": scope,
        "installation_authorized": False,
        "runtime_ABI_verified": False,
    }
    return scope, report
